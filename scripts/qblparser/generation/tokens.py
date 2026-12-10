from __future__ import annotations

import difflib
import functools
import re
from typing import Any, Dict, List, Mapping, MutableMapping, Optional, Tuple

FIELD_TOKEN = re.compile(r"\[\[fid:([^|\]]+)(?:\|([^\]]+))?\]\]")


FORMULA_PROPERTIES = ("Formula", "ColorFormula")


def _literal_spans(text: str) -> List[Tuple[int, int]]:
    spans: List[Tuple[int, int]] = []
    start: Optional[int] = None
    index = 0
    while index < len(text):
        char = text[index]
        if start is not None:
            if char == "\\":
                index += 2
                continue
            if char == '"':
                spans.append((start, index + 1))
                start = None
            index += 1
            continue
        if char == '"':
            start = index
        elif text.startswith("//", index):
            newline = text.find("\n", index)
            index = len(text) if newline < 0 else newline
            continue
        elif char == "[" and not text.startswith("[[fid:", index):
            close = text.find("]", index)
            if close > index:
                index = close + 1
                continue
        index += 1
    if start is not None:
        spans.append((start, len(text)))
    return spans


@functools.lru_cache(maxsize=1)
def _record_field_functions() -> Tuple[frozenset, frozenset]:
    from qblparser.qbl_schema.formula_functions import FUNCTIONS

    always, mixed = set(), set()
    for name, signatures in FUNCTIONS.items():
        if any(sig.replace(" ", "").startswith("RecordList,Number") for sig in signatures):
            (always if all(sig.replace(" ", "").startswith("RecordList,")
                           for sig in signatures) else mixed).add(name.lower())
    always.add("getrecordbyuniquefield")
    return frozenset(always), frozenset(mixed)


def _record_variables(text: str) -> frozenset:
    return frozenset(name.lower() for name in
                     re.findall(r"\bvar\s+RecordList\s+(\w+)", text, re.IGNORECASE))


def _is_record_field_argument(text: str, spans: List[Tuple[int, int]],
                              start: int, end: int) -> bool:
    def in_literal(position: int) -> bool:
        return any(a <= position < b for a, b in spans)

    always, over_records = _record_field_functions()
    before = text[:start].rstrip()
    after = text[end:].lstrip()
    if not before.endswith(",") or not (after.startswith(")") or after.startswith(",")):
        return False
    depth = 0
    for index in range(len(before) - 1, -1, -1):
        if in_literal(index):
            continue
        char = before[index]
        if char == ")":
            depth += 1
        elif char == "(":
            if depth == 0:
                name = re.search(r"([A-Za-z_]\w*)\s*$", before[:index])
                if not name:
                    return False
                function = name.group(1).lower()
                if function in always:
                    return True
                if function not in over_records:
                    return False
                first = before[index + 1:].lstrip().lower()
                if first.startswith("getrecords(") or first.startswith("getrecords "):
                    return True
                variable = re.match(r"\$(\w+)", first)
                return bool(variable) and variable.group(1) in _record_variables(text)
            depth -= 1
    return False


class FieldTokenError(ValueError):
    pass


def _ids(document: Mapping[str, Any]) -> Tuple[Dict[Tuple[str, str], Any], Dict[str, str]]:
    ids: Dict[Tuple[str, str], Any] = {}
    names: Dict[str, str] = {}
    for app in (document.get("Resources") or {}).values():
        if not isinstance(app, Mapping) or app.get("Type") != "QB::Application":
            continue
        for key, table in (app.get("Tables") or {}).items():
            name = (table.get("Properties") or {}).get("Name")
            if not isinstance(name, str):
                continue
            names[key] = name
            for item in (table.get("Fields") or {}).values():
                label = (item.get("Properties") or {}).get("Label")
                if isinstance(label, str) and item.get("Id") is not None:
                    ids[(name, label)] = item["Id"]
    return ids, names


def resolve_field_tokens(document: MutableMapping[str, Any]) -> int:
    ids, names = _ids(document)
    tables = set(names.values())
    problems: List[str] = []
    count = 0

    def resolve(text: str, table: Optional[str], where: str, formula: bool = False) -> str:
        nonlocal count
        spans = _literal_spans(text) if formula else []

        def replace(match: "re.Match[str]") -> str:
            nonlocal count
            first, second = match.group(1).strip(), match.group(2)
            if second is not None:
                key = (first, second.strip())
            elif table is not None:
                key = (table, first)
            else:
                problems.append(f"{match.group(0)} in {where} names no table; write "
                                f"[[fid:<table>|{first}]] outside a table")
                return match.group(0)
            if key in ids:
                if (formula and not any(a <= match.start() < b for a, b in spans)
                        and not _is_record_field_argument(text, spans, match.start(),
                                                          match.end())):
                    if key[0] != table:
                        problems.append(
                            f"{match.group(0)} in {where}: a formula reads only its own "
                            f"record's fields; use a lookup or summary field, or put the "
                            f"token inside a query string")
                        return match.group(0)
                    count += 1
                    return f"[_fid_{ids[key]}]"
                count += 1
                return str(ids[key])
            if key[0] not in tables:
                close = difflib.get_close_matches(key[0], tables, n=1)
                hint = f"; did you mean '{close[0]}'?" if close else ""
                problems.append(f"{match.group(0)} in {where}: no table '{key[0]}'{hint}")
            else:
                labels = [label for (name, label) in ids if name == key[0]]
                close = difflib.get_close_matches(key[1], labels, n=1)
                hint = f"; did you mean '{close[0]}'?" if close else ""
                problems.append(f"{match.group(0)} in {where}: '{key[0]}' has no field "
                                f"'{key[1]}'{hint}")
            return match.group(0)

        return FIELD_TOKEN.sub(replace, text)

    def walk(node: Any, table: Optional[str], where: str, formula: bool = False) -> Any:
        if isinstance(node, str):
            return resolve(node, table, where, formula) if "[[fid:" in node else node
        if isinstance(node, MutableMapping):
            for key in list(node.keys()):
                node[key] = walk(node[key], table, f"{where}.{key}",
                                 key in FORMULA_PROPERTIES)
            return node
        if isinstance(node, list):
            for index, value in enumerate(node):
                node[index] = walk(value, table, f"{where}[{index}]")
            return node
        return node

    for resource_key, resource in (document.get("Resources") or {}).items():
        if isinstance(resource, MutableMapping) and resource.get("Type") == "QB::Application":
            for key, value in list(resource.items()):
                if key == "Tables":
                    for table_key, table in (value or {}).items():
                        walk(table, names.get(table_key), f"{resource_key}.Tables.{table_key}")
                else:
                    resource[key] = walk(value, None, f"{resource_key}.{key}")
        else:
            walk(resource, None, str(resource_key))

    if problems:
        raise FieldTokenError("; ".join(problems))
    return count


__all__ = ["FIELD_TOKEN", "FieldTokenError", "resolve_field_tokens"]
