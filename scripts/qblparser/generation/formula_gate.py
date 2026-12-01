from __future__ import annotations

from typing import Any, Dict, List, Mapping, Sequence

from qblparser.qbl_schema.formula_functions import FUNCTIONS

BLOCKING_CODES = frozenset({"FML001", "FML003", "FML004", "FML005", "FML006"})

FUNCTION_COUNT = len(FUNCTIONS)


def enforce_formulas(findings: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    enforced: List[Dict[str, Any]] = []
    for finding in findings:
        copy = dict(finding)
        if copy.get("Code") in BLOCKING_CODES:
            copy["Severity"] = "error"
            copy["Gate"] = "formulas"
        enforced.append(copy)
    return enforced


def formula_summary(findings: Sequence[Mapping[str, Any]]) -> str:
    blocking = sum(1 for f in findings if f.get("Code") in BLOCKING_CODES)
    advisory = sum(1 for f in findings if f.get("Code") == "FML007")
    return (f"formulas: syntax, functions ({FUNCTION_COUNT} known) and types checked; "
            f"{blocking} blocking, {advisory} advisory")


__all__ = ["BLOCKING_CODES", "enforce_formulas", "formula_summary"]
