#!/usr/bin/env python3
"""Build QBL from an `AppSpec`, check it with Quickbase's syntax check, and deploy it.

    python3 scripts/build_qbl.py template --out spec.py
    python3 scripts/build_qbl.py requirements stories.md --out requirements.py
    python3 scripts/build_qbl.py check   spec.py
    python3 scripts/build_qbl.py build   spec.py --out app.qbl.yaml
    python3 scripts/build_qbl.py create  app.qbl.yaml
    python3 scripts/build_qbl.py fetch-deployed <solutionId> --out current.qbl.yaml
    python3 scripts/build_qbl.py update  <solutionId> app.qbl.yaml --confirm <solutionId>
    python3 scripts/build_qbl.py cleanup
    python3 scripts/build_qbl.py review  export.qbl.yaml --spec spec.py --digest app.md
    python3 scripts/build_qbl.py selftest

`check` and `build` run every offline gate and then Quickbase's syntax check
(`POST /v1/solutions/syntaxcheck`), which reads the document and creates nothing.
`build` writes the document only when no gate reports an error. With no stored
token the syntax check is skipped and the output says the document is unchecked
by Quickbase; `--no-platform-check` skips it on purpose.

`create` deploys: it re-runs the offline gates and the syntax check, and only
when both are clean makes one real application in your realm. The call is written
to a cleanup ledger before it is sent, so a create that hangs can be found.

## The spec is a Python file

An `AppSpec` is a tree of dataclasses with defaults, and the defaults are the
point: the spec carries no logical IDs, no numeric IDs, no containers and no
built-in fields, because those are decisions with a right answer that the
builder makes. The consequence is that a spec file is **executed**. Never run
a spec file that arrived from somewhere else.

## The gates

    1  compile        is the spec expressible at all
    1a requirements   does every acceptance criterion trace to what meets it
    1b design         is the data model one an application should have
    1c code pages     does each code page clear the rules it must
    2  offline        schema, references, values, structure, formulas
    2b formulas       every formula is valid syntax, calls real functions and
                      returns the right type
    3  conformance    does each node have a shape Quickbase accepts
    3b behaviour      no step writing nothing, no state nothing sets
    3c create catalog does the document match a shape known to fail a create
    4  syntax check   does Quickbase accept the document   (needs a stored token)
    5  deploy         `create` or `update`                   (it mutates)

Gates 1 to 4 run in `check` and `build`. `create` and `update` re-run the ones
that need only the finished document before they send anything.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import cleanup_ledger  # noqa: E402
import qb_auth
import qb_solutions
import qb_update
from qb_common import (
    EXIT_FINDINGS,
    EXIT_INPUT,
    EXIT_OK,
    SkillInputError,
    application_name,
    counts,
    document_gates,
    document_yaml,
    emit,
    group_by_code,
    load_document,
    render_gate_line,
    render_groups,
    risk_lines,
    run_guarded,
    sha256_file,
    sha256_text,
)

from qblparser.generation import (  # noqa: E402
    AppSpec,
    QBLCompileError,
    QBLGenerationError,
    build_app,
    compile_app,
    create_risks,
    extract_requirements,
    formula_summary,
    plan_update,
    requirements_module,
    review_export,
    traceability,
)
from qblparser.generation.compiler import QBL_VERSION  # noqa: E402
from qblparser.syntax_check import submission_digest  # noqa: E402


TEMPLATE = '''\
"""A starter `AppSpec`. Edit and run:

    python3 scripts/build_qbl.py check  this_file.py
    python3 scripts/build_qbl.py build  this_file.py --out app.qbl.yaml

The module must define `SPEC`. Everything importable from
`qblparser.generation` is available; `references/spec-reference.md` lists every
spec class, every attribute, and the closed value sets.
"""

from qblparser.generation import (
    AppSpec,
    CriterionSpec,
    DashboardSpec,
    DashboardWidgetSpec,
    FieldSpec,
    FormColumnSpec,
    FormElementSpec,
    FormSectionSpec,
    FormSpec,
    DecisionSpec,
    RelationshipSpec,
    ReportSpec,
    RequirementSpec,
    RoleSpec,
    TableSpec,
)

# What was asked for, and what meets it. Draft these from a requirements
# document with `build_qbl.py requirements <file.md>`; every criterion names the
# artifacts that meet it, or says why it is not built and who agreed.
REQUIREMENTS = [
    RequirementSpec("R-1", "Track projects by client", criteria=[
        CriterionSpec("R-1.AC1", "Each project belongs to one client",
                      met_by=["relationship:Clients/Projects"]),
        CriterionSpec("R-1.AC2", "Active projects are listed on the dashboard",
                      met_by=["report:Projects/Active Projects", "dashboard:Overview"]),
    ]),
]

# Choices the requirements left open. `source="builder"` blocks the build until
# `confirmed_by` records the person who agreed.
DECISIONS = [
    DecisionSpec("D-1", "Which statuses does a project move through?",
                 "Planned, Active, Done", source="user",
                 affects=["field:Projects/Status"]),
]

SPEC = AppSpec(
    name="Project Tracker",
    tables=[
        TableSpec(
            "Clients",
            fields=[
                FieldSpec("Client Name"),
                FieldSpec("Account Manager", "User"),
            ],
            reports=[ReportSpec("All Clients", kind="Table")],
            # Omit `form` entirely and the table still gets a modern FormV2
            # listing its fields. Name one to say more than that.
            form=FormSpec("Client Form", sections=[
                FormSectionSpec("Details", columns=[
                    FormColumnSpec(["Client Name", "Account Manager"]),
                ]),
            ]),
        ),
        TableSpec(
            "Projects",
            fields=[
                FieldSpec("Project Name"),
                FieldSpec("Budget", "Currency", properties={"DecimalPlaces": 2}),
                FieldSpec("Status", "TextMultipleChoice",
                          choices=["Planned", "Active", "Done"]),
            ],
            reports=[ReportSpec("Active Projects", kind="Table")],
            form=FormSpec("Project Form", sections=[
                # Two columns. Leave `layout_width` alone and the section's
                # twelve are split between them.
                FormSectionSpec("Overview", columns=[
                    FormColumnSpec(["Project Name", "Related Clients"]),
                    FormColumnSpec(["Budget", "Status"]),
                ]),
                # A column holds more than labels: prose, a group, a field
                # under its own label, or an embedded report.
                FormSectionSpec("Notes", columns=[
                    FormColumnSpec([
                        FormElementSpec(
                            content="<p>Update the status before each review.</p>"),
                    ]),
                ]),
            ]),
        ),
    ],
    relationships=[RelationshipSpec("Clients", "Projects")],
    roles=[RoleSpec("Viewer")],
    # Drop this and a dashboard like it is built anyway, with one widget per
    # table. Either way it is the page everyone opens on - the QB::HomePage
    # the platform insists on is emitted beside it and left empty.
    dashboards=[DashboardSpec("Overview", widgets=[
        DashboardWidgetSpec(kind="Table", title="Active Projects",
                            table="Projects", report="Active Projects", width=6),
        DashboardWidgetSpec(kind="Table", title="Clients",
                            table="Clients", report="All Clients", width=6),
    ])],
    requirements=REQUIREMENTS,
    decisions=DECISIONS,
)
'''


def _load_spec(path: str) -> AppSpec:
    """Import a spec file and return its `SPEC`.

    A missing or wrongly-typed `SPEC` is reported as an input problem rather
    than a traceback, because it is by far the most common mistake and the
    traceback for it says nothing useful.
    """
    file_path = Path(path)
    if not file_path.is_file():
        raise SkillInputError(f"no such spec file: {path}")

    module_spec = importlib.util.spec_from_file_location(
        "qbl_app_spec", str(file_path.resolve()))
    if module_spec is None or module_spec.loader is None:  # pragma: no cover
        raise SkillInputError(f"{file_path.name} cannot be imported as Python")

    module = importlib.util.module_from_spec(module_spec)
    try:
        module_spec.loader.exec_module(module)
    except SyntaxError as exc:
        raise SkillInputError(
            f"{file_path.name} line {exc.lineno}: {exc.msg}") from exc
    except Exception as exc:  # noqa: BLE001
        raise SkillInputError(
            f"{file_path.name} raised while being read: "
            f"{type(exc).__name__}: {exc}") from exc

    spec = getattr(module, "SPEC", None)
    if spec is None:
        raise SkillInputError(
            f"{file_path.name} defines no `SPEC`. The module must assign an "
            "`AppSpec` to a module-level name `SPEC`.")
    if not isinstance(spec, AppSpec):
        raise SkillInputError(
            f"{file_path.name} defines `SPEC` as {type(spec).__name__}, not an "
            "`AppSpec`.")
    return spec


def _run_gates(spec: AppSpec, *, conformance_codes=("GEN001", "GEN003")) -> Dict[str, Any]:
    """Build and gate, returning everything without deciding anything.

    `raise_on_error=False` so a caller sees every finding at once: a document
    with four problems should be reported with four, not one per run.
    """
    try:
        document, findings = build_app(
            spec,
            conformance_codes=conformance_codes, raise_on_error=False)
    except QBLCompileError as exc:
        return {"compiled": False, "stage": "compile", "reason": str(exc),
                "document": None, "findings": [], "risks": []}
    except QBLGenerationError as exc:
        return {"compiled": False, "stage": "gate", "reason": str(exc),
                "document": None, "findings": exc.findings, "risks": []}
    return {
        "compiled": True, "stage": "", "reason": "",
        "document": document, "findings": findings,
        "risks": create_risks(document),
        "traceability": traceability(spec),
    }


def _parse_rename(text: str):
    """`$Table_X:$Field_New=$Field_Old` -> `(("$Table_X", "$Field_New"), "$Field_Old")`."""
    try:
        target, old = text.split("=", 1)
        table, new = target.split(":", 1)
    except ValueError:
        raise SkillInputError(
            f"--rename {text!r}: expected $Table_X:$Field_New=$Field_Old")
    return (table.strip(), new.strip()), old.strip()


def _reconcile(args, result: Dict[str, Any], spec: AppSpec = None) -> None:
    """Fit the document to the solution it will replace, when one was given.

    A PUT that moves a deployed node's numeric id hangs and applies nothing,
    and a PUT that omits a field deletes it and its data without a warning.
    A spec numbers by position and names by label, so an edited spec does both
    unless its document is reconciled against an export of the solution first.
    Data loss becomes a blocking `UPD001`.
    """
    deployed_path = getattr(args, "deployed", None)
    if not deployed_path or not result["compiled"]:
        return
    from qblparser import load_qbl_file

    renames = dict(_parse_rename(text) for text in (args.rename or []))
    source = compile_app(spec, resolve_tokens=False) if spec is not None else result["document"]
    try:
        plan = plan_update(source, load_qbl_file(deployed_path), renames=renames)
    except ValueError as exc:
        raise SkillInputError(f"--rename or a field token: {exc}")
    result["document"] = plan.document
    result["findings"] = list(result["findings"]) + plan.findings()
    result["update_plan"] = {
        "deployed": deployed_path,
        "pinned": [{"node": path[-1], "sent": sent, "deployed": kept}
                   for path, sent, kept in plan.pinned],
        "reassigned": [{"node": path[-1], "sent": sent, "assigned": new}
                       for path, sent, new in plan.reassigned],
        "removed": [{"node": path[-1], "type": qbl_type}
                    for path, qbl_type in plan.removed],
        "field_tokens": plan.field_tokens,
    }


def _traceability_lines(summary) -> List[str]:
    """The build's claims about its requirements, for the person who owns them."""
    if not summary or not summary["criteria"]:
        return ["TRACEABILITY", "",
                "  No requirements in the spec, so nothing here says this document "
                "does what was asked (REQ000).", ""]
    counts_by = summary["counts"]
    lines = ["TRACEABILITY", "",
             "  " + ", ".join(f"{count} {status.replace('_', ' ')}"
                              for status, count in counts_by.items() if count)
             + f" - of {len(summary['criteria'])} criteria", ""]
    for row in summary["criteria"]:
        met = ", ".join(row["met_by"]) or "-"
        lines.append(f"  {row['criterion']:<12} {row['status']:<12} {met}")
    lines.append("")
    if summary["departures"]:
        lines += ["DEPARTURES FROM THE REQUIREMENTS", ""]
        for row in summary["departures"]:
            who = row["confirmed_by"] or "NOT CONFIRMED"
            lines.append(f"  {row['criterion']} ({row['status']}): {row['note']} "
                         f"- agreed by {who}")
        lines.append("")
    if summary["decisions"]:
        lines += ["DECISIONS", ""]
        for row in summary["decisions"]:
            who = row["confirmed_by"] or "NOT CONFIRMED"
            lines.append(f"  {row['id']}: {row['question']} -> {row['choice']} "
                         f"[{row['source']}; {who}]")
        lines.append("")
    if summary["runtime_tests"]:
        lines += ["RUNTIME TEST PLAN", "",
                  "  What only a run against real records can prove. Gate 5 and "
                  "these are not the same thing: a create proves the document "
                  "builds, these prove the application works.", ""]
        for row in summary["runtime_tests"]:
            lines.append(f"  {row['criterion']}: {row['note'] or '(no test written)'}")
        lines.append("")
    return lines


# --------------------------------------------------------------------------
# Gate 4: Quickbase's syntax check
# --------------------------------------------------------------------------

STORE_TOKEN_HOW = ("store one with `python3 scripts/store_token.py`, which you run "
                   "yourself in a terminal")
UNCHECKED = "this document is unchecked by Quickbase"


def _gate_base(text: str) -> Dict[str, Any]:
    return {"state": "", "reason": "", "detail": "", "findings": [], "errors": 0,
            "warnings": 0, "realm_host": "", "relayed": False,
            "digest": submission_digest(text)}


def _fold_check(base: Dict[str, Any], outcome: qb_solutions.CheckOutcome, realm_host: str,
                *, relayed: bool = False) -> Dict[str, Any]:
    """A `CheckOutcome` as the gate's own record."""
    gate = dict(base, realm_host=realm_host, relayed=relayed)
    if outcome.state == qb_solutions.CHECKED:
        gate.update(state="checked", findings=list(outcome.findings),
                    errors=outcome.error_count, warnings=outcome.warning_count)
    elif outcome.state == qb_solutions.CREDENTIAL_REFUSED:
        gate.update(state="unavailable", reason="credential",
                    detail="Quickbase refused the token"
                    + (f" (HTTP {outcome.http})" if outcome.http else "")
                    + ": it may have expired, may belong to another realm, or its user "
                    "may not be allowed to use the syntax check. " + STORE_TOKEN_HOW[0].upper()
                    + STORE_TOKEN_HOW[1:] + " again. The token is never shown.")
    else:
        gate.update(state="unavailable", reason="failed",
                    detail=outcome.detail or "no answer about the document")
    return gate


def _run_check(text: str, realm_host: str, timeout: int, base: Optional[Dict[str, Any]] = None
               ) -> Dict[str, Any]:
    """Run the syntax check with the stored token. Sends nothing else, changes nothing."""
    base = base or _gate_base(text)
    try:
        outcome = qb_solutions.syntax_check(text, realm_host, timeout=timeout)
    except qb_auth.AuthError as exc:
        return dict(base, state="unavailable", reason="no-token", realm_host=realm_host,
                    detail=str(exc))
    return _fold_check(base, outcome, realm_host)


def _syntax_sidecar(target: Path) -> Path:
    return Path(str(target) + ".json")


def _platform_gate(args, text: str, *, command: str) -> Dict[str, Any]:
    """Gate 4 for `check` and `build`: the syntax check of exactly `text`.

    One of four states. `checked`: Quickbase answered (its findings are in
    `findings`). `skipped`: not run, because `--no-platform-check` was given or no
    token is stored. `unavailable`: a token is stored (or a relayed answer was
    given) and the check still could not be had. `relay-written`: the text to be
    checked elsewhere was written and nothing was sent.
    """
    base = _gate_base(text)
    write_out = getattr(args, "write_submission", None)
    read_in = getattr(args, "platform_response", None)
    if write_out and read_in:
        raise SkillInputError("--write-submission and --platform-response are two "
                              "separate runs of the same command")
    if args.no_platform_check:
        if write_out or read_in:
            raise SkillInputError("--no-platform-check cannot be combined with "
                                  "--write-submission or --platform-response")
        return dict(base, state="skipped", reason="flag")

    if write_out:
        realm_host = _realm_host(args, relay=True)
        target = Path(write_out)
        target.write_text(text, encoding="utf-8")
        _syntax_sidecar(target).write_text(json.dumps({
            "digest": base["digest"], "realm_host": realm_host, "command": command,
            "spec": str(getattr(args, "spec", ""))}, indent=2) + "\n", encoding="utf-8")
        return dict(base, state="relay-written", realm_host=realm_host,
                    submission=str(target))

    if read_in:
        if not args.submission:
            raise SkillInputError("pass --submission <file>: the file --write-submission wrote")
        sent_path = Path(args.submission)
        meta = qb_update.read_json(_syntax_sidecar(sent_path))
        if not meta or not sent_path.is_file():
            raise SkillInputError("the submission written by --write-submission is missing")
        submitted = sent_path.read_text(encoding="utf-8")
        if submission_digest(submitted) != meta.get("digest"):
            raise SkillInputError("the submission file changed after it was written; "
                                  "write it again")
        if submission_digest(text) != meta.get("digest"):
            raise SkillInputError("the document built now is not the one that was submitted "
                                  "(the spec changed); write the submission again")
        try:
            meta_host = qb_auth.normalize_realm(meta.get("realm_host")).host
        except qb_auth.AuthError:
            raise SkillInputError("the submission's realm is not a valid realm host")
        if getattr(args, "realm", None) and \
                qb_auth.normalize_realm(args.realm).host != meta_host:
            raise SkillInputError("--realm is not the realm the submission was written for")
        try:
            saved = json.loads(Path(args.platform_response).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SkillInputError(f"cannot read the platform response: {exc}")
        try:
            outcome = qb_solutions.ingest_syntax_response(saved, submitted)
        except qb_solutions.RelayError as exc:
            raise SkillInputError(f"refused: {exc}")
        return _fold_check(base, outcome, meta_host, relayed=True)

    info = qb_auth.status()
    if not info["present"]:
        return dict(base, state="skipped", reason="no-token")
    try:
        realm_host = _realm_host(args, relay=False)
    except qb_auth.AuthError as exc:
        return dict(base, state="unavailable", reason="no-token", detail=str(exc))
    return _run_check(text, realm_host, getattr(args, "timeout", None)
                      or qb_solutions.DEFAULT_CHECK_TIMEOUT, base)


def _gate_summary(gate: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The part of the gate worth keeping in JSON output and the build record."""
    if not gate:
        return {"ran": False, "state": "not-run"}
    return {"ran": gate["state"] == "checked", "state": gate["state"],
            "reason": gate.get("reason", ""), "errors": gate["errors"],
            "warnings": gate["warnings"], "digest": gate["digest"],
            "realm_host": gate.get("realm_host", ""), "relayed": gate.get("relayed", False),
            "detail": gate.get("detail", "")}


def _skip_note(gate: Dict[str, Any]) -> str:
    if gate.get("reason") == "flag":
        return f"--no-platform-check was given, so {UNCHECKED}"
    return (f"no Quickbase token is stored on this machine, so {UNCHECKED}; "
            + STORE_TOKEN_HOW)


def _gate4_line(gate: Optional[Dict[str, Any]], findings) -> str:
    name = "4 syntax check"
    if gate is None:
        return f"  {name:22} {'NOT RUN':9} fix the errors above first"
    state = gate["state"]
    if state == "checked":
        line = render_gate_line(name, findings)
        return line + (" (relayed)" if gate.get("relayed") else "")
    if state == "skipped":
        return f"  {name:22} {'SKIPPED':9} {_skip_note(gate)}"
    if state == "relay-written":
        return f"  {name:22} {'PENDING':9} text written for the relay; nothing was sent"
    return f"  {name:22} {'NOT RUN':9} the check could not run: {gate['detail']}"


def _plt_lines(findings) -> List[str]:
    lines = ["QUICKBASE SYNTAX CHECK", ""]
    for found in findings[:60]:
        where = f" ({found['Location']})" if found.get("Location") else ""
        lines.append(f"  [{str(found['Severity']).lower()}] {found['Code']}: "
                     f"{found['Problem']}{where}")
    if len(findings) > 60:
        lines.append(f"  ... and {len(findings) - 60} more; re-run with --format json")
    lines.append("")
    return lines


def _apply_gate4(args, result: Dict[str, Any], *, command: str) -> None:
    """Run gate 4 on the finished document and fold its findings into `result`."""
    result["platform"] = None
    if not result["compiled"]:
        return
    tally = counts(result["findings"])
    if tally["errors"] or [r for r in result["risks"] if r.severity == "error"]:
        return   # not worth sending: fix the offline errors first
    gate = _platform_gate(args, document_yaml(result["document"]), command=command)
    result["platform"] = gate
    result["findings"] = list(result["findings"]) + gate["findings"]


def _report(result: Dict[str, Any], *, wrote: str = "") -> List[str]:
    lines: List[str] = []

    if not result["compiled"]:
        lines += [
            f"COMPILE FAILED at gate 1 ({result['stage']})", "",
            result["reason"], "",
            "Nothing was generated and nothing was sent to Quickbase.",
        ]
        if result["findings"]:
            lines += ["", "Findings gathered before it stopped:", ""]
            lines += render_groups(group_by_code(result["findings"]))
        return lines

    findings = result["findings"]
    risks = result["risks"]
    tally = counts(findings)

    def prefixed(*prefixes):
        return [f for f in findings if str(f.get("Code", "")).startswith(prefixes)]

    offline = prefixed("SCH", "REF", "VAL", "STR", "FML")
    risk_errors = [risk for risk in risks if risk.severity == "error"]
    gate = result.get("platform")
    plt = prefixed("PLT-")
    unchecked = bool(gate and gate["state"] == "skipped")

    if tally["errors"] or risk_errors:
        lines.append(f"NOT WRITTEN - {tally['errors'] + len(risk_errors)} error(s)")
    elif gate and gate["state"] == "unavailable":
        lines.append("NOT WRITTEN - Quickbase's syntax check could not run")
    elif gate and gate["state"] == "relay-written":
        lines.append("NOT WRITTEN - the text to check was written; nothing was sent")
    elif wrote:
        lines.append(f"BUILT - wrote {wrote}" + (" (unchecked by Quickbase)" if unchecked else ""))
    else:
        lines.append("PASSES THE OFFLINE GATES - nothing written (`check`)" if unchecked
                     else "BUILDS CLEANLY - nothing written (`check`)")
    lines += ["", "GATES", "", f"  {'1 compile':22} {'PASS':9}"]
    lines.append(render_gate_line("1a requirements", prefixed("REQ", "DEC")))
    lines.append(render_gate_line("1b design review", prefixed("DSN")))
    if prefixed("CPG"):
        lines.append(render_gate_line("1c code page review", prefixed("CPG")))
    lines.append(render_gate_line("2 offline layers", offline))
    lines.append(render_gate_line("3 conformance", prefixed("GEN")))
    lines.append(render_gate_line("3b behaviour", prefixed("BHV")))
    lines.append(f"  {'3c create catalog':22} {'FAIL' if risk_errors else 'PASS':9} "
                 f"{len(risk_errors)} error(s), {len(risks) - len(risk_errors)} suspect(s)")
    lines.append(_gate4_line(gate, plt))
    lines.append(f"  {'5 deploy':22} {'NOT RUN':9} `create` and `update` deploy to your realm")
    lines.append("")

    if gate and gate["state"] != "checked":
        lines += ["UNCHECKED: Quickbase has not checked this document; do not report it "
                  "as checked.", ""]
    if gate and gate["state"] == "skipped":
        lines += [f"NOT CHECKED BY QUICKBASE: {_skip_note(gate)}.", ""]
    if gate and gate["state"] == "unavailable":
        lines += ["QUICKBASE'S SYNTAX CHECK COULD NOT RUN", "", f"  {gate['detail']}", "",
                  "  Run the command again. To go on without it, pass --no-platform-check; "
                  f"{UNCHECKED}.", ""]
    if gate and gate["state"] == "relay-written":
        lines += [f"wrote the exact text to check: {gate['submission']}",
                  f"digest: {gate['digest']}", f"realm: {gate['realm_host']}", "",
                  "Nothing has been sent. Have the extension tool POST that text to "
                  "Quickbase's syntax check, save its JSON response unchanged to a file, "
                  "then run this command again with --platform-response <file> "
                  f"--submission {gate['submission']}.", ""]

    if prefixed("CPG"):
        lines.append("Every code page here is a DRAFT. It needs a developer's review "
                     "and testing before it is deployed, and nothing in "
                     "these gates has executed it. Gate 1c is pattern matching over its "
                     "source, not a security review.")
        lines.append("")

    lines += _traceability_lines(result.get("traceability"))

    update = result.get("update_plan")
    if update:
        lines += [f"UPDATE PLAN against {update['deployed']}", ""]
        lines.append(f"  {len(update['pinned'])} node(s) moved back to their deployed id, "
                     f"{len(update['reassigned'])} new node(s) given a free one, "
                     f"{len(update['removed'])} deployed node(s) the PUT will delete.")
        for entry in update["removed"]:
            lines.append(f"    deletes {entry['type']} {entry['node']}")
        lines.append("")

    if risks:
        lines += ["CREATE-FAILURE CATALOG", "",
                  "Shapes Quickbase is known not to create. An error here will "
                  "fail the create.", ""]
        lines += risk_lines(risks)

    if plt:
        lines += _plt_lines(plt)
    other = [f for f in findings if not str(f.get("Code", "")).startswith("PLT-")]
    if other:
        lines += ["FINDINGS", ""] + render_groups(group_by_code(other))
    elif not risks and not plt:
        lines += ["No findings from any gate that ran.", ""]

    if gate and gate["state"] == "checked" and not gate["errors"]:
        lines += ["", "Quickbase's syntax check accepts this document. That means Quickbase "
                  "can read it as QBL; it is not a promise that the create will succeed, "
                  "and it does not show that the application meets its requirements."]
    elif not gate or gate["state"] != "checked":
        lines += ["", "Gates 1 to 3c are checks this Skill makes itself. Quickbase's own "
                  "syntax check (gate 4) is separate, and a clean offline report is not a "
                  "promise that Quickbase will accept the document."]
    return lines


def _conformance_codes(args):
    if args.conformance_codes:
        return tuple(code.strip() for code in args.conformance_codes.split(",")
                     if code.strip())
    return ("GEN001", "GEN003")


def _payload(args, result, wrote) -> Dict[str, Any]:
    findings = result["findings"]
    risks = result["risks"]
    tally = counts(findings)
    risk_errors = [risk for risk in risks if risk.severity == "error"]
    return {
        "spec": args.spec,
        "compiled": result["compiled"],
        "compile_error": result["reason"],
        "written": wrote,
        # False when this run wrote no document (`check`, a refusal, a relay step).
        "document_written": bool(wrote),
        # True whenever gate 4 did not give a clean answer from Quickbase about this
        # exact document: skipped, `--no-platform-check`, relay text written, or no
        # answer. An exit of 0 does not mean the document was checked; read this.
        "unchecked": (result.get("platform") or {}).get("state") != "checked",
        "gates": {
            "compile": {"ran": True, "passed": result["compiled"]},
            "offline_and_conformance": {"counts": tally},
            "formulas": {"ran": result["compiled"],
                         "summary": formula_summary(findings)},
            "create_catalog": {"ran": result["compiled"], "errors": len(risk_errors),
                               "suspects": len(risks) - len(risk_errors)},
            "syntax_check": _gate_summary(result.get("platform")),
            "deploy": {"ran": False},
        },
        "findings": group_by_code(findings),
        "syntax_check_findings": (result.get("platform") or {}).get("findings", []),
        "risks": [{"code": risk.code, "severity": risk.severity, "where": risk.location,
                   "problem": risk.problem, "fix": risk.fix} for risk in risks],
        "update_plan": result.get("update_plan"),
        "traceability": result.get("traceability"),
        "blocking": bool(not result["compiled"] or tally["errors"] or risk_errors),
        # Quickbase's syntax check was asked for and could not be had.
        "check_unavailable": bool((result.get("platform") or {}).get("state") == "unavailable"),
    }


def _exit_for(payload: Dict[str, Any]) -> int:
    if payload["blocking"]:
        return EXIT_FINDINGS
    return EXIT_INPUT if payload["check_unavailable"] else EXIT_OK


def _check(args) -> int:
    spec = _load_spec(args.spec)
    result = _run_gates(spec, conformance_codes=_conformance_codes(args))
    _reconcile(args, result, spec)
    _apply_gate4(args, result, command="check")
    payload = _payload(args, result, wrote="")
    emit(payload, _report(result), args.format)
    return _exit_for(payload)


def _build(args) -> int:
    spec = _load_spec(args.spec)
    result = _run_gates(spec, conformance_codes=_conformance_codes(args))
    _reconcile(args, result, spec)
    _apply_gate4(args, result, command="build")
    payload = _payload(args, result, wrote="")
    gate = result.get("platform")
    if payload["blocking"] or payload["check_unavailable"] or (
            gate and gate["state"] == "relay-written"):
        emit(payload, _report(result), args.format)
        return _exit_for(payload)

    out_path = Path(args.out) if args.out else Path("app.qbl.yaml")
    out_path.write_text(document_yaml(result["document"]))
    deployed = Path(args.deployed) if args.deployed else None
    record = qb_update.write_build_record(out_path, deployed=deployed,
                                          syntax_check=_gate_summary(gate))
    payload["written"] = str(out_path)
    payload["document_written"] = True
    payload["build_record"] = str(qb_update.build_record_path(out_path))
    lines = _report(result, wrote=out_path.name)
    if deployed is not None and not (record["deployed"] or {}).get("solution_id"):
        lines += ["", "Note: that export was not fetched with `fetch-deployed`, so nothing "
                  "records which solution it is, and `update` will refuse this document."]
    emit(payload, lines, args.format)
    return EXIT_OK


def _requirements(args) -> int:
    """Draft a requirements module from a requirements document."""
    source = Path(args.source)
    if not source.is_file():
        raise SkillInputError(f"no such requirements document: {args.source}")
    kwargs = {}
    if args.id_pattern:
        kwargs["requirement_id"] = args.id_pattern
    if args.decision_pattern:
        kwargs["decision_id"] = args.decision_pattern
    found, decisions = extract_requirements(source.read_text(encoding="utf-8"), **kwargs)
    if not found:
        raise SkillInputError(
            f"{source.name}: no requirement found. A requirement starts on a line "
            f"that leads with its id (`**US-1 - Title**`, `### BR-3: Title`); pass "
            f"--id-pattern if the ids look different.")
    text = requirements_module(found, decisions, source=source.name)
    criteria = sum(len(item.criteria) or 1 for item in found)
    if args.out:
        out = Path(args.out)
        if out.exists() and not args.force:
            raise SkillInputError(f"{out} already exists; pass --force to overwrite it")
        out.write_text(text)
    payload = {"requirements": len(found), "criteria": criteria,
               "decisions": len(decisions),
               "must_confirm": [d.id for d in decisions if d.must_confirm],
               "written": args.out or ""}
    lines = [f"Drafted {len(found)} requirement(s), {criteria} criteria to trace, "
             f"{len(decisions)} decision(s)"
             + (f" ({len(payload['must_confirm'])} to confirm before building: "
                f"{', '.join(payload['must_confirm'])})" if payload["must_confirm"] else "")
             + ".",
             "",
             "Every criterion starts untraced, so `check` fails on each (REQ001) "
             "until it names what meets it or says why not.",
             f"wrote {args.out}" if args.out else ""]
    if not args.out:
        sys.stdout.write(text)
        return EXIT_OK
    emit(payload, lines, args.format)
    return EXIT_OK


def _review(args) -> int:
    """Review a deployed export: behaviour, lost traces, and a digest to read."""
    from qblparser import load_qbl_file

    export_path = Path(args.export)
    if not export_path.is_file():
        raise SkillInputError(f"no such export: {args.export}")
    spec = _load_spec(args.spec) if args.spec else None
    result = review_export(load_qbl_file(str(export_path)), spec,
                           formula_limit=None if args.full_formulas else 600)
    if args.digest:
        Path(args.digest).write_text(result["digest"])
    findings = result["findings"]
    tally = counts(findings)
    lines = [f"REVIEW of {export_path.name}", "",
             f"  {tally['errors']} error(s), {tally['warnings']} warning(s) from the "
             f"behaviour checks" + (" and the deployed trace" if spec else "") + ".",
             (f"  Digest written to {args.digest} ({len(result['digest'])} characters) - "
              f"give it, with the requirements, to a reviewer who did not write the "
              f"spec." if args.digest else "  Pass --digest to write the application "
              f"digest a reviewer scores the criteria against."), ""]
    lines += _traceability_lines(result["traceability"]) if spec else []
    if findings:
        lines += ["FINDINGS", ""] + render_groups(group_by_code(findings))
    payload = {"export": str(export_path), "findings": group_by_code(findings),
               "counts": tally, "digest": args.digest or "",
               "traceability": result["traceability"]}
    emit(payload, lines, args.format)
    return EXIT_FINDINGS if tally["errors"] else EXIT_OK


def _template(args) -> int:
    if args.out:
        out_path = Path(args.out)
        if out_path.exists() and not args.force:
            raise SkillInputError(
                f"{out_path} already exists; pass --force to overwrite it")
        out_path.write_text(TEMPLATE)
        print(f"wrote {out_path}")
    else:
        sys.stdout.write(TEMPLATE)
    return EXIT_OK


# --------------------------------------------------------------------------
# create: deploy a document that has passed every gate
# --------------------------------------------------------------------------

def _ledger_path(args) -> Path:
    """One ledger for the workflow: `--ledger`, else `qbl-cleanup.json` in the cwd."""
    if getattr(args, "ledger", None):
        return Path(args.ledger)
    return cleanup_ledger.default_path()


def _sent_call(ledger_path: Path, *, purpose: str, app_name: str, source_sha: str,
               sent_sha: str, realm_host: str, call: str, send):
    """Write a PENDING entry, make the request, then update that entry.

    `(entry, outcome)`. If the request never left (no usable credential) the
    pending entry is removed again; any other interruption leaves it `PENDING`
    for `cleanup` to list.
    """
    entry = cleanup_ledger.begin(
        ledger_path, purpose=purpose, app_name=app_name, source_sha256=source_sha,
        sent_sha256=sent_sha, realm_host=realm_host, call=call)
    try:
        outcome = send()
    except (qb_auth.AuthError, SkillInputError):
        cleanup_ledger.discard(ledger_path, entry["id"])
        raise
    return cleanup_ledger.finish(ledger_path, entry["id"], outcome), outcome


def _realm_host(args, *, relay: bool) -> str:
    """The realm to send to. The stored one, unless a relay names it.

    A stored token works only in the realm it was created in, so a different
    `--realm` is refused rather than sent. For a relayed call the extension holds
    the token and `--realm` names where it will send.
    """
    given = qb_auth.normalize_realm(args.realm).host if getattr(args, "realm", None) else ""
    if relay:
        if given:
            return given
        try:
            return qb_auth.stored_realm_host()
        except qb_auth.AuthError:
            raise SkillInputError("pass --realm <realm> for a relayed call: the extension "
                                  "sends it, and this machine holds no stored token to read "
                                  "the realm from")
    try:
        stored = qb_auth.stored_realm_host()
    except qb_auth.AuthError as exc:
        raise SkillInputError(str(exc))
    if given and given != stored:
        raise SkillInputError(f"the stored token is for {stored}, not {given}; a user "
                              "token works only in its own realm")
    return stored


def _gate_failure_lines(gated: Dict[str, Any]) -> List[str]:
    lines = [f"NOT SENT - the document fails {gated['errors']} offline gate error(s)", ""]
    lines += render_groups(group_by_code(gated["findings"]))
    lines += risk_lines(gated["risks"])
    lines.append("Nothing was sent to Quickbase, so nothing needs deleting.")
    return lines


def _outcome_lines(outcome: qb_solutions.Outcome, *, name: str, realm_host: str) -> List[str]:
    lines = [f"{outcome.outcome} - {name!r} on {realm_host}"
             + (f" (HTTP {outcome.http})" if outcome.http else ""), ""]
    if outcome.solution_id:
        lines.append(f"  solution id: {outcome.solution_id}")
    for app_id in outcome.app_ids:
        lines.append(f"  app: {cleanup_ledger.app_link(realm_host, app_id)}")
    if outcome.outcome == qb_solutions.TIMEOUT:
        lines += ["", cleanup_ledger.TIMEOUT_NOTE]
    elif outcome.outcome == qb_solutions.ERROR:
        lines += ["", outcome.detail or "no readable answer", cleanup_ledger.ERROR_NOTE]
    if outcome.findings:
        lines += ["", "FINDINGS FROM QUICKBASE", ""]
        lines += render_groups(group_by_code(outcome.findings))
    nameless = outcome.outcome == qb_solutions.REJECTED and all(
        "failure in creating one of the resources" in f.get("Problem", "")
        for f in outcome.findings if f.get("Severity") != "Warning") and outcome.findings
    if nameless:
        lines += ["That message names no resource. Re-run `check` and read the "
                  "create-failure catalog (gate 3c) for this document; if it lists "
                  "nothing, simplify the part of the spec added most recently and build "
                  "again.", ""]
    for hint in outcome.hints:
        lines.append(f"  hint: {hint}")
    return lines


def _relayed_check_ok(path: Path, text: str, realm_host: str) -> Optional[str]:
    """Why a relayed create may not go ahead, or `None` if the document was checked.

    A relayed create has no token here, so the syntax check cannot be run by this
    script. It goes ahead only when `build` recorded a clean check of exactly this
    document (a check made by relay, or one made with a stored token).
    """
    record = qb_update.read_json(qb_update.build_record_path(path)) or {}
    check = record.get("syntax_check") or {}
    if (record.get("document_sha256") == sha256_file(path)
            and check.get("state") == "checked" and check.get("errors", 1) == 0
            and check.get("digest") == submission_digest(text)
            and check.get("realm_host") == realm_host):
        return None
    return ("this relayed create has no recorded clean syntax check for this exact "
            "document in this realm. Build it with `build ... --write-submission` and "
            "`--platform-response` so Quickbase's check is recorded, or pass "
            f"--no-platform-check to deploy it anyway ({UNCHECKED}).")


def _create(args) -> int:
    path = Path(args.document)
    document = load_document(str(path))
    gated = document_gates(document)
    relay_out = bool(args.write_submission)
    relay_in = bool(args.platform_response)
    if relay_out and relay_in:
        raise SkillInputError("--write-submission and --platform-response are two "
                              "separate runs of the same command")
    if not gated["passed"]:
        emit({"sent": False, "errors": gated["errors"],
              "findings": group_by_code(gated["findings"])},
             _gate_failure_lines(gated), args.format)
        return EXIT_FINDINGS

    source_sha = sha256_file(path)
    text = path.read_text(encoding="utf-8")
    app_name = application_name(document)
    purpose = "deliverable"
    ledger_path = _ledger_path(args)
    cleanup_ledger.preflight(ledger_path)   # a corrupt ledger refuses before any request
    relay = relay_out or relay_in
    realm_host = _realm_host(args, relay=relay)
    # A second create of the same document in the same realm makes a second real
    # application. Refuse unless the user said, in so many words, to deploy another.
    earlier = None if relay_in else cleanup_ledger.earlier_create(
        cleanup_ledger.load(ledger_path), source_sha, realm_host)
    if earlier is not None and not getattr(args, "again", False):
        where = earlier.get("solution_id") or f"entry #{earlier['id']}"
        emit({"sent": False, "earlier_solution_id": earlier.get("solution_id", ""),
              "earlier_entry": earlier["id"]},
             [f"NOT SENT - this document was already created in {realm_host} "
              f"(solution id {where}, ledger entry #{earlier['id']}).", "",
              "A second create makes a second real application. To deploy another copy "
              "on purpose, run the command again with --again; the earlier one is then "
              "listed by `cleanup` as superseded, so that you can delete one of them.", "",
              "Nothing was sent, so nothing needs deleting."], args.format)
        return EXIT_FINDINGS
    submission = Path(args.submission) if args.submission else path.parent / "qbl-submission.yaml"

    # Gate 4. Nothing is sent to /v1/solutions unless Quickbase's syntax check has
    # accepted this exact text, or the caller said, in so many words, to skip it.
    if args.no_platform_check:
        gate = dict(_gate_base(text), state="skipped", reason="flag", realm_host=realm_host)
    elif relay:
        why = _relayed_check_ok(path, text, realm_host)
        if why:
            emit({"sent": False, "syntax_check": {"state": "not-recorded"}},
                 ["NOT SENT - " + why, "", "Nothing was sent to Quickbase, so nothing "
                  "needs deleting."], args.format)
            return EXIT_INPUT
        gate = dict(_gate_base(text), state="checked", realm_host=realm_host, relayed=True)
    else:
        gate = _run_check(text, realm_host, args.timeout)
    if gate["state"] == "unavailable" or gate["errors"]:
        if gate["state"] == "unavailable":
            lines = ["NOT SENT - Quickbase's syntax check could not run", "",
                     f"  {gate['detail']}", "",
                     "Try again. To deploy without it, pass --no-platform-check; "
                     f"{UNCHECKED}."]
        else:
            lines = [f"NOT SENT - Quickbase's syntax check found {gate['errors']} error(s)", ""]
            lines += _plt_lines(gate["findings"])
            lines.append("Fix the spec and rebuild.")
        lines += ["", "Nothing was sent to /v1/solutions, so nothing needs deleting."]
        emit({"sent": False, "syntax_check": _gate_summary(gate),
              "findings": group_by_code(gate["findings"])}, lines, args.format)
        return EXIT_FINDINGS if gate["state"] == "checked" else EXIT_INPUT
    check_lines = ([f"Syntax check: {_skip_note(gate)}."] if gate["state"] == "skipped" else
                   [f"Syntax check: Quickbase accepts the document ({gate['warnings']} "
                    "warning(s))."])
    if gate["state"] == "checked" and gate["warnings"]:
        check_lines += [""] + _plt_lines(gate["findings"])

    if relay_out:
        target = Path(args.write_submission)
        target.write_text(text, encoding="utf-8")
        # The extension is about to send this text, so the entry is written now.
        pending = cleanup_ledger.begin(
            ledger_path, purpose=purpose, app_name=app_name, source_sha256=source_sha,
            sent_sha256=sha256_text(text), realm_host=realm_host, relay=True)
        Path(str(target) + ".json").write_text(json.dumps({
            "text_sha256": sha256_text(text), "app_name": app_name,
            "source_sha256": source_sha, "realm_host": realm_host,
            "entry": pending["id"], "document": str(path)}, indent=2) + "\n",
            encoding="utf-8")
        lines = check_lines + ["", f"wrote the exact text to send: {target}",
                 f"sha256: {sha256_text(text)}",
                 f"application name in it: {app_name!r}",
                 f"realm: {realm_host}", "",
                 "Nothing has been sent. Have the extension tool POST that text, save its "
                 "JSON response unchanged to a file, then run this command again with "
                 f"--platform-response <file> --submission {target}."]
        emit({"submission": str(target), "sha256": sha256_text(text), "app_name": app_name,
              "realm_host": realm_host, "syntax_check": _gate_summary(gate),
              "unchecked": gate["state"] != "checked"}, lines, args.format)
        return EXIT_OK

    if relay_in:
        sent_path = Path(args.submission) if args.submission else submission
        meta = qb_update.read_json(Path(str(sent_path) + ".json"))
        if not meta or not sent_path.is_file():
            raise SkillInputError("the submission written by --write-submission is missing; "
                                  "pass it with --submission")
        text = sent_path.read_text(encoding="utf-8")
        if sha256_text(text) != meta.get("text_sha256"):
            raise SkillInputError("the submission file changed after it was written; "
                                  "write it again")
        if meta.get("source_sha256") != source_sha:
            raise SkillInputError("the submission was written from a different version of "
                                  "this document")
        try:
            saved = json.loads(Path(args.platform_response).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SkillInputError(f"cannot read the platform response: {exc}")
        try:
            outcome = qb_solutions.ingest_platform_response(saved, text)
        except qb_solutions.RelayError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return EXIT_INPUT   # could not answer: nothing was recorded as an outcome
        # The sidecar is data to check, not instructions: the purpose is always
        # `deliverable`, and the realm is validated again.
        app_name = str(meta.get("app_name") or app_name)
        try:
            meta_host = qb_auth.normalize_realm(meta.get("realm_host")).host
        except qb_auth.AuthError:
            raise SkillInputError("the submission's realm is not a valid realm host")
        # Always compared, whether or not --realm was given: the realm the submission
        # names must be the realm this run targets and, unless the check was skipped
        # on purpose, the realm the recorded check was made for.
        if meta_host != realm_host:
            raise SkillInputError(f"the submission was written for {meta_host}, but this "
                                  f"run targets {realm_host}")
        if not args.no_platform_check:
            recorded = ((qb_update.read_json(qb_update.build_record_path(path)) or {})
                        .get("syntax_check") or {}).get("realm_host")
            if recorded != meta_host:
                raise SkillInputError("the submission names a realm other than the one the "
                                      "recorded syntax check was made for")
        realm_host = meta_host
        pending_id = meta.get("entry")
        known = cleanup_ledger.load(ledger_path)["entries"]
        mine = next((e for e in known if e.get("id") == pending_id), None)
        if mine is not None and mine.get("outcome") != cleanup_ledger.PENDING:
            raise SkillInputError(
                f"ledger entry #{pending_id} for this submission is already finished "
                f"({mine.get('outcome')}); this response was ingested before. Nothing was "
                "changed. To deploy again, write a new submission.")
        if outcome.solution_id and any(e.get("solution_id") == outcome.solution_id
                                       for e in known):
            raise SkillInputError(
                f"solution {outcome.solution_id} is already in the ledger; nothing was "
                "changed.")
        pending = next((e for e in known
                        if e.get("id") == pending_id and e.get("outcome") ==
                        cleanup_ledger.PENDING and e.get("relay")
                        and e.get("sent_sha256") == sha256_text(text)
                        and e.get("source_sha256") == source_sha), None)
        if pending is None:
            pending = cleanup_ledger.begin(
                ledger_path, purpose=purpose, app_name=app_name, source_sha256=source_sha,
                sent_sha256=sha256_text(text), realm_host=realm_host, relay=True)
        entry = cleanup_ledger.finish(ledger_path, pending["id"], outcome)
    else:
        entry, outcome = _sent_call(
            ledger_path, purpose=purpose, app_name=app_name, source_sha=source_sha,
            sent_sha=sha256_text(text), realm_host=realm_host, call=cleanup_ledger.POST_CALL,
            send=lambda: qb_solutions.create(text, realm_host=realm_host,
                                             timeout=args.timeout))

    lines = check_lines + [""] + _outcome_lines(outcome, name=app_name, realm_host=realm_host)
    lines += ["", f"ledger entry #{entry['id']} ({entry['purpose']}) in {ledger_path}"]
    if outcome.clean:
        lines.append("This is the application you asked for; it is not on the cleanup list.")
    payload = {**outcome.as_dict(), "ledger": str(ledger_path), "entry": entry["id"],
               "purpose": entry["purpose"], "app_name": app_name, "realm_host": realm_host,
               "syntax_check": _gate_summary(gate), "unchecked": gate["state"] != "checked"}
    emit(payload, lines, args.format)
    return EXIT_OK if outcome.clean else EXIT_FINDINGS


# --------------------------------------------------------------------------
# fetch-deployed, update, cleanup
# --------------------------------------------------------------------------

def _fetch_deployed(args) -> int:
    qb_solutions.validate_solution_id(args.solution_id)
    out = Path(args.out)
    if out.exists() and not args.force:
        raise SkillInputError(f"{out} already exists; pass --force to replace it")
    realm_host = _realm_host(args, relay=False)
    version = args.qbl_version or QBL_VERSION
    status, text, timed_out = qb_solutions.export(
        args.solution_id, realm_host=realm_host, qbl_version=version, timeout=args.timeout)
    if timed_out or not 200 <= status < 300:
        print(f"fetch failed: {'no response within the timeout' if timed_out else f'HTTP {status}'}"
              + ("" if timed_out else f": {text[:300]}"), file=sys.stderr)
        return EXIT_FINDINGS
    out.write_bytes(text.encode("utf-8"))   # exact bytes: the digest is compared later
    qb_update.write_deployed_record(out, solution_id=args.solution_id,
                                    realm_host=realm_host, qbl_version=version)
    emit({"written": str(out), "solution_id": args.solution_id, "realm_host": realm_host},
         [f"wrote {out} ({len(text)} characters) for solution {args.solution_id} on "
          f"{realm_host}", "",
          "Build the edit against it: `build_qbl.py build spec.py --deployed "
          f"{out} --out app.qbl.yaml`."], args.format)
    return EXIT_OK


def _read_as_guarded(path: Path, guarded_sha: str) -> str:
    """The document's text, only if it is still exactly what `check_guards` hashed."""
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise qb_update.UpdateRefused(f"cannot read {path.name} as UTF-8 text: {exc}")
    if sha256_text(text) != guarded_sha:
        raise qb_update.UpdateRefused(
            f"{path.name} changed after the update guards read it, so the text that was "
            "checked is not the text the guards approved. Nothing was changed; build it "
            "again and run the command again.")
    return text


def _update(args) -> int:
    path = Path(args.document)
    dry_run = bool(getattr(args, "dry_run", False))
    ledger_path = _ledger_path(args)
    qb_solutions.validate_solution_id(args.solution_id)
    results: List[str] = []
    try:
        if not dry_run and (not args.solution_id or args.confirm != args.solution_id):
            raise qb_update.UpdateRefused(
                "--confirm must equal the solution id exactly. Re-run with "
                f"`--confirm {args.solution_id}` only after the user has said yes to this "
                "specific update (run `--dry-run` first and show its output).")
        realm_host = _realm_host(args, relay=False)
        cleanup_ledger.preflight(ledger_path)   # refuses before any request
        checked = qb_update.check_guards(
            solution_id=args.solution_id, confirm=args.confirm, document=path,
            ledger_path=ledger_path, realm_host=realm_host,
            require_confirm=not dry_run, results=results)
        # One read of the bytes the guards hashed: the text that is checked and the
        # text that is PUT are exactly these, or nothing is sent.
        text = _read_as_guarded(path, checked.source_sha256)
        document = load_document(str(path))
        _read_as_guarded(path, checked.source_sha256)   # and still, after parsing
        gated = document_gates(document)
        if not gated["passed"]:
            raise qb_update.UpdateRefused(
                f"the document now fails {gated['errors']} offline gate error(s); fix it, "
                "rebuild it, then update.")
        results.append("the document passes the offline gates")
        # Gate 4, before the dry run and again before the PUT: both run this code.
        # It checks the exact text a PUT would send. There is no way to skip it.
        gate = _run_check(text, realm_host, args.timeout)
        if gate["state"] == "unavailable":
            raise qb_update.UpdateRefused(
                "Quickbase's syntax check could not run, so this document cannot be "
                f"checked before it replaces a deployed solution: {gate['detail']} "
                "Nothing was changed. Run the command again.")
        if gate["errors"]:
            raise qb_update.UpdateRefused(
                f"Quickbase's syntax check found {gate['errors']} error(s) in this document; "
                "fix the spec, rebuild, then update. Nothing was changed.\n"
                + "\n".join(_plt_lines(gate["findings"])))
        results.append("Quickbase's syntax check accepts the document "
                       f"({gate['warnings']} warning(s))")
        # Re-fetch the deployed solution: it must still be the export this was built with.
        fetched = qb_update.read_json(qb_update.deployed_record_path(checked.deployed_export)) or {}
        status, fresh, timed_out = qb_solutions.export(
            args.solution_id, realm_host=realm_host,
            qbl_version=str(fetched.get("qbl_version") or QBL_VERSION), timeout=args.timeout)
        if timed_out or not 200 <= status < 300:
            raise qb_update.UpdateRefused(
                "could not re-fetch the deployed solution to check it "
                + ("(no response within the timeout)" if timed_out else f"(HTTP {status})")
                + "; nothing was changed.")
        if not qb_update.fresh_matches_built(fresh, checked):
            raise qb_update.UpdateRefused(
                "the deployed solution has changed since the export this document was "
                f"built against (its sha256 differs). Run `fetch-deployed {args.solution_id} "
                f"--out {checked.deployed_export.name} --force` and rebuild the document, "
                "then update.")
        results.append("the deployed solution still matches the export it was built against")
        fresh_sha = sha256_text(fresh)
        if not dry_run:
            if not cleanup_ledger.has_recent_dry_run(
                    cleanup_ledger.load(ledger_path), solution_id=args.solution_id,
                    document_sha256=checked.source_sha256, export_sha256=fresh_sha,
                    realm_host=realm_host):
                raise qb_update.UpdateRefused(
                    "no `update --dry-run` was recorded in the ledger in the last 60 "
                    "minutes for this solution id, this document and the deployed solution "
                    "as it is now. Run `update <solutionId> <document> --dry-run`, show its "
                    "output to the user, and get their explicit yes first.")
        with tempfile.TemporaryDirectory() as scratch:
            fresh_path = Path(scratch) / "deployed.qbl.yaml"
            fresh_path.write_bytes(fresh.encode("utf-8"))
            rows = qb_update.deletion_preview(document, load_document(str(fresh_path)))
    except qb_update.UpdateRefused as exc:
        if dry_run and results:
            print("\n".join(["DRY RUN - guards that passed before the refusal", ""]
                            + [f"  ok: {line}" for line in results]), file=sys.stderr)
        print(f"refused: {exc}", file=sys.stderr)
        return EXIT_FINDINGS

    if dry_run:
        cleanup_ledger.record_dry_run(
            ledger_path, solution_id=args.solution_id, document_sha256=checked.source_sha256,
            export_sha256=fresh_sha, realm_host=realm_host)
        lines = [f"DRY RUN - update of solution {args.solution_id} on {realm_host}", "",
                 "Nothing was updated or created; the dry run itself is noted in the ledger "
                 "(it unlocks `update` for 60 minutes, for this document only). The deployed "
                 "solution was read once (GET) and the document was sent to Quickbase's "
                 "syntax check, which changes nothing.", "", "GUARDS"]
        lines += [f"  ok: {line}" for line in results]
        lines += ["  (--confirm is not needed for a dry run)", "", "DELETION PREVIEW"]
        lines += qb_update.preview_lines(rows)
        lines += ["", "To apply it, only after the user has approved this exact preview: "
                  f"`update {args.solution_id} {path} --confirm {args.solution_id}`"]
        emit({"dry_run": True, "sent": False, "guards": results, "deletes": rows,
              "realm_host": realm_host}, lines, args.format)
        return EXIT_OK

    lines = [f"UPDATING solution {args.solution_id} on {realm_host}", ""]
    lines += qb_update.preview_lines(rows)
    print("\n".join(lines))
    entry, outcome = _sent_call(
        ledger_path, purpose="update", app_name=application_name(document),
        source_sha=checked.source_sha256, sent_sha=checked.source_sha256,
        realm_host=realm_host, call=cleanup_ledger.PUT_CALL,
        send=lambda: qb_solutions.update(
            args.solution_id, text, realm_host=realm_host,
            qbl_version=str(document.get("Version") or QBL_VERSION), timeout=args.timeout))
    out_lines = [""] + _outcome_lines(outcome, name=application_name(document),
                                      realm_host=realm_host)
    out_lines += ["", f"ledger entry #{entry['id']} in {ledger_path}", ""]
    out_lines += cleanup_ledger.cleanup_lines(cleanup_ledger.load(ledger_path))
    emit({**outcome.as_dict(), "deletes": rows, "ledger": str(ledger_path)},
         out_lines, args.format)
    return EXIT_OK if outcome.outcome == qb_solutions.UPDATED else EXIT_FINDINGS


def _cleanup(args) -> int:
    ledger_path = _ledger_path(args)
    if args.mark_deleted:
        marked = cleanup_ledger.mark_deleted(ledger_path, args.mark_deleted)
        if not marked:
            print(f"no undeleted ledger entry matches {args.mark_deleted!r}", file=sys.stderr)
            return EXIT_FINDINGS
        print(f"recorded {marked} entr{'y' if marked == 1 else 'ies'} as deleted")
    ledger = cleanup_ledger.load(ledger_path)
    pending = cleanup_ledger.to_delete(ledger)
    emit({"ledger": str(ledger_path), "pending": pending},
         cleanup_ledger.cleanup_lines(ledger), args.format)
    return EXIT_OK


# --------------------------------------------------------------------------
# selftest
# --------------------------------------------------------------------------

def _selftest(args) -> int:
    """Prove this Skill's own wiring. Sends nothing and reads no credential."""
    import tempfile

    from qblparser.generation import ChartSpec, FieldSpec, TableSpec

    checks = []
    namespace: Dict[str, Any] = {}
    exec(compile(TEMPLATE, "<template>", "exec"), namespace)  # noqa: S102
    spec = namespace.get("SPEC")
    checks.append(("the starter template is a valid AppSpec",
                   isinstance(spec, AppSpec), type(spec).__name__))

    result = _run_gates(spec)
    checks.append(("the template compiles", result["compiled"], result["reason"][:80]))
    if result["compiled"]:
        tally = counts(result["findings"])
        checks.append(("the template has no offline or conformance errors",
                       tally["errors"] == 0, f"{tally['errors']} error(s)"))
        checks.append(("it matches no known create failure",
                       not [r for r in result["risks"] if r.severity == "error"],
                       str([r.code for r in result["risks"]])))
        text = document_yaml(result["document"])
        checks.append(("it re-emits as QBL YAML", "QB::Application" in text,
                       f"{len(text)} chars"))
        gated = document_gates(result["document"])
        checks.append(("the document-level gates pass it", gated["passed"],
                       f"{gated['errors']} error(s)"))
        digest = submission_digest(text)
        answered = qb_solutions.ingest_syntax_response(
            {"http_status": 207, "sha256": digest,
             "body": {"errors": ["BadProperty: KeyField in $Table_X at Line 95, Column 20"],
                      "warnings": []}}, text)
        found = answered.findings[0] if answered.findings else {}
        checks.append(("a relayed syntax-check answer becomes a PLT finding with its line",
                       answered.state == qb_solutions.CHECKED and answered.error_count == 1
                       and found.get("Code") == "PLT-BadProperty" and found.get("Line") == 95,
                       str(found.get("Code"))))
        try:
            qb_solutions.ingest_syntax_response({"sha256": "0" * 64, "body": {"errors": []}}, text)
            refused_other = False
        except qb_solutions.RelayError:
            refused_other = True
        checks.append(("a syntax-check answer for another document is refused",
                       refused_other, ""))

    refused = _run_gates(
        AppSpec(name="Refusal check",
                tables=[TableSpec("T", fields=[FieldSpec("Amount", "Currency"),
                                               FieldSpec("Kind", "Text")],
                                  charts=[ChartSpec("Share", kind="Donut",
                                                    value_field="Amount",
                                                    category_field="Kind")])]))
    checks.append(("an uncreatable chart kind is refused at compile",
                   not refused["compiled"], refused["reason"][:80] or "compiled!"))

    from qblparser.generation import CriterionSpec, DecisionSpec, RequirementSpec

    traced = _run_gates(
        AppSpec(name="Trace check", tables=[TableSpec("T", fields=[FieldSpec("Name")])],
                requirements=[RequirementSpec("R-1", "x", criteria=[
                    CriterionSpec("R-1.AC1", "untraced")])],
                decisions=[DecisionSpec("D-1", "q", "c")]))
    blocked = sorted({f["Code"] for f in traced["findings"]
                      if f.get("Severity") != "Warning"} & {"REQ001", "DEC001"})
    checks.append(("an untraced criterion and an unconfirmed builder choice block",
                   blocked == ["DEC001", "REQ001"], ", ".join(blocked)))

    # Quickbase saves a formula without reading it, so the formula gate's
    # refusal is exercised: a function borrowed from a spreadsheet must block.
    invented = _run_gates(
        AppSpec(name="Formula check", tables=[TableSpec("T", fields=[
            FieldSpec("Name"),
            FieldSpec("Name Length", "Numeric::Formula", formula="Len([Name])")])]))
    refused_formula = sorted({f["Code"] for f in invented["findings"]
                              if str(f.get("Severity", "")).lower() == "error"
                              and str(f.get("Code", "")).startswith("FML")})
    checks.append(("a formula calling a function Quickbase lacks is refused (FML004)",
                   refused_formula == ["FML004"], ", ".join(refused_formula)))

    checks.append(("a bare realm gains the default domain",
                   qb_auth.normalize_realm("MyRealm").host == "myrealm.quickbase.com", ""))
    try:
        qb_auth.normalize_realm("https://evil/x")
        realm_ok = False
    except qb_auth.AuthError:
        realm_ok = True
    checks.append(("a realm that is not a hostname is refused", realm_ok, ""))

    created = qb_solutions.parse_response(200, json.dumps(
        {"solutionId": "s-1", "apps": [{"id": "bxxxxxxxx1"}]}))
    rejected = qb_solutions.parse_response(400, json.dumps(
        {"errors": [{"code": "BadProperty", "message": "x"}]}))
    hung = qb_solutions.parse_response(0, "", timed_out=True)
    checks.append(("a create answer is read as created, rejected or timed out",
                   (created.clean and created.app_ids == ["bxxxxxxxx1"]
                    and rejected.outcome == qb_solutions.REJECTED
                    and hung.outcome == qb_solutions.TIMEOUT), ""))

    with tempfile.TemporaryDirectory() as scratch:
        ledger = Path(scratch) / cleanup_ledger.LEDGER_NAME
        cleanup_ledger.record(ledger, purpose="deliverable", app_name="A", source_sha256="a",
                              sent_sha256="a", realm_host="example.quickbase.com",
                              outcome=created)
        cleanup_ledger.record(ledger, purpose="deliverable", app_name="A", source_sha256="a",
                              sent_sha256="a", realm_host="example.quickbase.com",
                              outcome=hung)
        data = cleanup_ledger.load(ledger)
        checks.append(("the ledger keeps a created deliverable off the cleanup list and "
                       "lists one that timed out",
                       data["entries"][0]["purpose"] == "deliverable"
                       and [e["outcome"] for e in cleanup_ledger.to_delete(data)] == ["TIMEOUT"],
                       ""))

    lines = ["selftest", ""]
    for name, passed, detail in checks:
        lines.append(f"  {'ok  ' if passed else 'FAIL'} {name}" + (f" ({detail})" if detail else ""))
    failed = [name for name, passed, _ in checks if not passed]
    payload = {"checks": [{"name": n, "passed": p, "detail": d} for n, p, d in checks],
               "failed": failed}
    emit(payload, lines, getattr(args, "format", "text"))
    return EXIT_FINDINGS if failed else EXIT_OK


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _add_gate_arguments(parser) -> None:
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--no-platform-check", action="store_true",
                        help="skip Quickbase's syntax check (gate 4); the output says the "
                             "document is unchecked by Quickbase")
    parser.add_argument("--realm", default=None,
                        help="the realm; the stored token's realm is used when omitted. "
                             "Needed only for a relayed check")
    parser.add_argument("--timeout", type=int, default=qb_solutions.DEFAULT_CHECK_TIMEOUT,
                        help="seconds to wait for the syntax check, in all (default: %(default)s)")
    parser.add_argument("--write-submission", default=None, metavar="FILE",
                        help="relay, step 1: write the exact text to check, with its digest, "
                             "and stop")
    parser.add_argument("--platform-response", default=None, metavar="FILE",
                        help="relay, step 2: ingest the saved syntax-check response")
    parser.add_argument("--submission", default=None, metavar="FILE",
                        help="the file --write-submission wrote (for --platform-response)")
    parser.add_argument("--conformance-codes", default=None,
                        help="comma-separated conformance codes (default: GEN001,GEN003; "
                             "add GEN002 to review a type's shape)")
    parser.add_argument("--deployed", default=None, metavar="EXPORT",
                        help="an export of the solution this document will replace by PUT "
                             "(from fetch-deployed): keeps every deployed id and reports "
                             "what the PUT would delete")
    parser.add_argument("--rename", action="append", metavar="T:NEW=OLD",
                        help="a field the spec renamed, as $Table_X:$Field_New=$Field_Old; "
                             "repeatable")


def _add_call_arguments(parser, *, relays: bool = False) -> None:
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--timeout", type=int, default=qb_solutions.DEFAULT_TIMEOUT,
                        help="seconds to wait for Quickbase (default: %(default)s)")
    parser.add_argument("--ledger", default=None,
                        help=f"cleanup ledger (default: ./{cleanup_ledger.LEDGER_NAME}, the "
                             "current directory, for every subcommand)")
    parser.add_argument("--realm", default=None,
                        help="the realm; the stored token's realm is used when omitted"
                             + (". Needed only for a relayed create" if relays else ""))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Build Quickbase QBL from an AppSpec, check it with Quickbase's syntax "
                    "check, and deploy it.")
    subcommands = parser.add_subparsers(dest="command", required=True)

    template = subcommands.add_parser("template", help="print a starter spec file")
    template.add_argument("--out", default=None, help="write here instead of stdout")
    template.add_argument("--force", action="store_true", help="overwrite an existing file")
    template.add_argument("--format", choices=("text", "json"), default="text")
    template.set_defaults(handler=_template)

    check = subcommands.add_parser("check", help="build and gate, writing nothing")
    check.add_argument("spec", help="path to a Python file defining SPEC")
    _add_gate_arguments(check)
    check.set_defaults(handler=_check)

    build = subcommands.add_parser("build", help="build, gate, and write the document")
    build.add_argument("spec", help="path to a Python file defining SPEC")
    build.add_argument("--out", default=None, help="where to write the QBL (default: app.qbl.yaml)")
    _add_gate_arguments(build)
    build.set_defaults(handler=_build)

    drafted = subcommands.add_parser(
        "requirements", help="draft requirements and decisions from a document")
    drafted.add_argument("source", help="a markdown requirements or stories document")
    drafted.add_argument("--out", default=None, help="write the module here")
    drafted.add_argument("--force", action="store_true", help="overwrite --out")
    drafted.add_argument("--id-pattern", default=None,
                         help="regex for a requirement id (default matches US-12, BR-AP-3, REQ-7)")
    drafted.add_argument("--decision-pattern", default=None,
                         help="regex for a decision id (default: D-4)")
    drafted.add_argument("--format", choices=("text", "json"), default="text")
    drafted.set_defaults(handler=_requirements)

    review = subcommands.add_parser("review", help="review a deployed export against its spec")
    review.add_argument("export", help="the solution's QBL export")
    review.add_argument("--spec", default=None, help="the spec it was built from")
    review.add_argument("--digest", default=None, help="write the application digest here")
    review.add_argument("--full-formulas", action="store_true",
                        help="keep formulas whole in the digest")
    review.add_argument("--format", choices=("text", "json"), default="text")
    review.set_defaults(handler=_review)

    create = subcommands.add_parser(
        "create", help="deploy the document: one real application in your realm, after "
                       "the offline gates and Quickbase's syntax check are clean")
    create.add_argument("document", help="a built QBL file")
    create.add_argument("--no-platform-check", action="store_true",
                        help="deploy without Quickbase's syntax check; the output says the "
                             "document is unchecked by Quickbase")
    create.add_argument("--write-submission", default=None, metavar="FILE",
                        help="relay, step 1: write the exact text to send and stop")
    create.add_argument("--platform-response", default=None, metavar="FILE",
                        help="relay, step 2: ingest the extension's saved JSON response")
    create.add_argument("--submission", default=None, metavar="FILE",
                        help="the file --write-submission wrote (for --platform-response)")
    create.add_argument("--again", action="store_true",
                        help="deploy this document again although the ledger shows it was "
                             "already created in this realm; the earlier application is "
                             "then listed by `cleanup` as superseded")
    _add_call_arguments(create, relays=True)
    create.set_defaults(handler=_create)

    fetch = subcommands.add_parser(
        "fetch-deployed", help="export a deployed solution as QBL (read-only)")
    fetch.add_argument("solution_id")
    fetch.add_argument("--out", required=True, help="where to write the export")
    fetch.add_argument("--force", action="store_true", help="overwrite --out")
    fetch.add_argument("--qbl-version", default=None,
                       help=f"QBL version to export (default: {QBL_VERSION})")
    _add_call_arguments(fetch)
    fetch.set_defaults(handler=_fetch_deployed)

    update = subcommands.add_parser(
        "update", help="PUT a checked document over a deployed solution")
    update.add_argument("solution_id")
    update.add_argument("document", help="the document built with --deployed")
    update.add_argument("--confirm", default=None, metavar="SOLUTION_ID",
                        help="the solution id again, typed out; only after the user's yes")
    update.add_argument("--dry-run", action="store_true",
                        help="print the deletion preview and the guard results, and send "
                             "no update (the deployed solution is read once)")
    _add_call_arguments(update)
    update.set_defaults(handler=_update)

    cleanup = subcommands.add_parser(
        "cleanup", help="list the applications that may still need attention")
    cleanup.add_argument("--ledger", default=None,
                         help=f"default: ./{cleanup_ledger.LEDGER_NAME} (the current directory)")
    cleanup.add_argument("--mark-deleted", default=None, metavar="SOLUTION_ID",
                         help="record a deletion you made (or an entry number for a timeout)")
    cleanup.add_argument("--format", choices=("text", "json"), default="text")
    cleanup.set_defaults(handler=_cleanup)

    selftest = subcommands.add_parser("selftest", help="check this Skill's own wiring")
    selftest.add_argument("--format", choices=("text", "json"), default="text")
    selftest.set_defaults(handler=_selftest)

    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(run_guarded(main))
