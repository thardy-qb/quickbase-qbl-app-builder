#!/usr/bin/env python3
"""A small client for the Quickbase Solutions API, and the reading of its answers.

    POST /v1/solutions/syntaxcheck   check QBL without creating anything
    POST /v1/solutions               create a solution from QBL
    PUT  /v1/solutions/{id}          replace a solution wholesale
    GET  /v1/solutions/{id}          export a solution as QBL

Standard library only (`urllib`). Each call returns an `Outcome` rather than
raising for anything the platform did: a create that hangs, or that never
answers within the timeout, is a result to record, not an exception, because it
may still finish on the server afterwards.

`parse_response` is pure. `ingest_platform_response` reads the answer saved by
a Claude extension that made the call on this Skill's behalf, and turns it into
the same `Outcome`. `syntax_check` runs Quickbase's syntax check on a document and
returns a `CheckOutcome`; `ingest_syntax_response` does the same for a relayed
answer, refusing one whose digest is not the document's.
"""

from __future__ import annotations

import json
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

import qb_auth
from qb_common import SkillInputError, sha256_text

import qblparser.syntax_check as qbl_syntax  # noqa: E402  (qb_common puts the library on sys.path)

API_BASE = "https://api.quickbase.com/v1/solutions"

CREATED = "CREATED"
REJECTED = "REJECTED"
TIMEOUT = "TIMEOUT"
ERROR = "ERROR"
UPDATED = "UPDATED"

DEFAULT_TIMEOUT = 180
DEFAULT_CHECK_TIMEOUT = 120

# The answers of a syntax check.
CHECKED = "CHECKED"                       # Quickbase answered about the document
CREDENTIAL_REFUSED = "CREDENTIAL_REFUSED"  # 401 or 403: the token was not accepted
CHECK_FAILED = "CHECK_FAILED"             # no answer about the document could be had


class RelayError(RuntimeError):
    """A relayed platform response that cannot be tied to the submission."""


@dataclass
class Outcome:
    outcome: str
    http: int = 0
    solution_id: str = ""
    app_ids: List[str] = field(default_factory=list)
    findings: List[Dict[str, Any]] = field(default_factory=list)
    detail: str = ""
    raw: str = ""
    hints: List[str] = field(default_factory=list)
    # True only for a relayed answer that carried a digest equal to the digest of
    # the text this Skill wrote. A direct call needs no digest and leaves it False.
    digest_verified: bool = False

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if str(f.get("Severity", "Error")).lower() != "warning")

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if str(f.get("Severity", "")).lower() == "warning")

    @property
    def clean(self) -> bool:
        return self.outcome == CREATED and self.error_count == 0

    def as_dict(self) -> Dict[str, Any]:
        return {"outcome": self.outcome, "http": self.http, "solution_id": self.solution_id,
                "app_ids": list(self.app_ids), "errors": self.error_count,
                "warnings": self.warning_count, "findings": self.findings,
                "detail": self.detail, "hints": self.hints}


@dataclass
class CheckOutcome:
    """What Quickbase's syntax check said about one document.

    `state` is `CHECKED` when Quickbase answered about the document (its errors
    and warnings are `findings`), `CREDENTIAL_REFUSED` when the token was not
    accepted, `CHECK_FAILED` when no answer could be had. Only `CHECKED` says
    anything about the document.
    """

    state: str
    findings: List[Dict[str, Any]] = field(default_factory=list)
    http: int = 0
    detail: str = ""
    digest_verified: bool = False

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if str(f.get("Severity", "Error")).lower() != "warning")

    @property
    def warning_count(self) -> int:
        return sum(1 for f in self.findings if str(f.get("Severity", "")).lower() == "warning")

    @property
    def clean(self) -> bool:
        return self.state == CHECKED and self.error_count == 0

    def as_dict(self) -> Dict[str, Any]:
        return {"state": self.state, "http": self.http, "errors": self.error_count,
                "warnings": self.warning_count, "findings": self.findings,
                "detail": self.detail, "digest_verified": self.digest_verified}


# --------------------------------------------------------------------------
# Reading an answer
# --------------------------------------------------------------------------

_APP_KEYS = ("appId", "appIds", "app_id", "app_ids", "applicationId", "applicationIds",
             "apps", "applications")
_ID_KEYS = ("id", "appId", "applicationId", "dbid")
# Where the ids are found: a create answers
# `createdResources: {apps: {<logical id>: <dbid>}, pipelines: {}}` and a PUT
# answers `resources: {apps: {<logical id>: <dbid>}}`.
_RESOURCE_KEYS = ("createdResources", "resources")
_DBID = re.compile(r"[a-z0-9]{6,12}")


def _collect_ids(value: Any) -> List[str]:
    found: List[str] = []
    if isinstance(value, str):
        if value.strip():
            found.append(value.strip())
    elif isinstance(value, Mapping):
        for key in _ID_KEYS:
            if isinstance(value.get(key), str) and value[key].strip():
                found.append(value[key].strip())
                break
    elif isinstance(value, (list, tuple)):
        for item in value:
            found.extend(_collect_ids(item))
    return found


def extract_app_ids(payload: Mapping[str, Any]) -> List[str]:
    """App ids from a create response, tolerant of where the platform puts them."""
    ids: List[str] = []
    for key in _RESOURCE_KEYS:
        resources = payload.get(key)
        if isinstance(resources, Mapping) and isinstance(resources.get("apps"), Mapping):
            ids.extend(str(value).strip() for value in resources["apps"].values()
                       if isinstance(value, str) and _DBID.fullmatch(value.strip()))
    for key in _APP_KEYS:
        if key in payload:
            ids.extend(_collect_ids(payload[key]))
    seen: List[str] = []
    for item in ids:
        if item not in seen:
            seen.append(item)
    return seen


def _as_finding(item: Any, severity: str) -> Dict[str, Any]:
    if isinstance(item, Mapping):
        code = str(item.get("code") or item.get("type") or item.get("errorCode") or "Error")
        message = str(item.get("message") or item.get("description") or item.get("detail")
                      or item.get("raw") or json.dumps(item, default=str))
        where = str(item.get("logicalId") or item.get("logicalID") or item.get("path")
                    or item.get("location") or "")
    else:
        code, message, where = "Error", str(item), ""
        # A platform error as a string, for example:
        # "BadProperty: SummarizeBy in $Chart_X at Line 783, Column 33"
        match = _PLATFORM_ERROR.match(message)
        if match:
            code = match.group("code")
            where = match.group("where") or ""
    return {"Code": f"PLT-{code}", "Severity": severity, "Problem": message, "Location": where}


_PLATFORM_ERROR = re.compile(r"(?P<code>[A-Z][A-Za-z]+): .*?(?: in (?P<where>\$\S+))?"
                             r"(?: at Line \d+, Column \d+)?$")


def _platform_lists(payload: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    """Where `errors` and `warnings` live: at the top, or (on a 400) under `description`.

    A typical rejection: `{"message": "Bad Request", "description": {"warnings": [],
    "errors": ["BadProperty: ... at Line 783, Column 33", ...]}}`.
    """
    nested = payload.get("description")
    if isinstance(nested, Mapping) and ("errors" in nested or "warnings" in nested):
        return [payload, nested]
    return [payload]


def _hints(text: str) -> List[str]:
    try:
        from qblparser.generation import classify_platform_error

        return [f"{d.means} Next: {d.next_step}" for d in classify_platform_error(text)[:3]]
    except Exception:  # noqa: BLE001
        return []


def parse_response(status: int, text: str, *, timed_out: bool = False,
                   expect_solution_id: bool = True, success_outcome: str = CREATED) -> Outcome:
    """Turn `(HTTP status, body)` into an `Outcome`. Pure; no network."""
    if timed_out:
        return Outcome(TIMEOUT, http=0, detail=text or "no response within the timeout",
                       raw="")
    raw = (text or "")[:4000]
    if (200 <= status < 300 and not expect_solution_id and not (text or "").strip()):
        return Outcome(success_outcome, http=status)
    try:
        payload = json.loads(text) if text else None
    except (TypeError, ValueError):
        payload = None
    if not isinstance(payload, Mapping):
        return Outcome(ERROR, http=status, detail=f"HTTP {status}: unreadable response",
                       raw=raw, hints=_hints(raw))

    findings: List[Dict[str, Any]] = []
    for source in _platform_lists(payload):
        findings += [_as_finding(item, "Error") for item in (source.get("errors") or [])]
    for source in _platform_lists(payload):
        findings += [_as_finding(item, "Warning") for item in (source.get("warnings") or [])]
    solution_id = str(payload.get("solutionId") or payload.get("id") or "")
    app_ids = extract_app_ids(payload)
    ok_status = 200 <= status < 300

    if any(f["Severity"] == "Error" for f in findings):
        return Outcome(REJECTED, http=status, solution_id=solution_id, app_ids=app_ids,
                       findings=findings, raw=raw, hints=_hints(raw))
    if ok_status and (solution_id or not expect_solution_id):
        return Outcome(success_outcome, http=status, solution_id=solution_id,
                       app_ids=app_ids, findings=findings, raw=raw)
    if 400 <= status < 500:
        description = payload.get("description")
        message = (payload.get("message")
                   or (description if isinstance(description, str) else "") or raw[:300])
        findings.append(_as_finding(message, "Error"))
        return Outcome(REJECTED, http=status, findings=findings, raw=raw, hints=_hints(raw))
    return Outcome(ERROR, http=status, findings=findings,
                   detail=f"HTTP {status}: no solutionId in the response" if ok_status
                   else f"HTTP {status}", raw=raw, hints=_hints(raw))


# --------------------------------------------------------------------------
# Making a call
# --------------------------------------------------------------------------

_SOLUTION_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def validate_solution_id(solution_id: Any) -> str:
    """A solution id (UUID or alias) safe to put in a URL, or `SkillInputError`."""
    if not isinstance(solution_id, str) or not _SOLUTION_ID.fullmatch(solution_id):
        raise SkillInputError("that is not a solution id: use the UUID or alias, "
                              "letters, digits, `-` and `_` only (at most 64)")
    return solution_id


def solution_url(solution_id: Any) -> str:
    return f"{API_BASE}/{urllib.parse.quote(validate_solution_id(solution_id), safe='')}"


class RedirectRefused(RuntimeError):
    """The server answered with a redirect; it is not followed."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect, so `Authorization` never follows one anywhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RedirectRefused(f"HTTP {code}: the server redirected, which is not followed")


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoRedirect)


def _is_timeout(exc: BaseException) -> bool:
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return True
    if isinstance(exc, urllib.error.URLError):
        return isinstance(exc.reason, (socket.timeout, TimeoutError))
    return False


class _Deadline(Exception):
    pass


def _read_until(response: Any, deadline: float, cancelled: threading.Event) -> bytes:
    """Read a body in chunks, checking the clock between them."""
    chunks: List[bytes] = []
    while True:
        if cancelled.is_set() or time.monotonic() >= deadline:
            raise _Deadline()
        chunk = response.read(65536)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


def _exchange(request: urllib.request.Request, timeout: int, deadline: float,
              cancelled: threading.Event, box: Dict[str, Any]) -> None:
    """The whole request, run in a worker so the caller can enforce one deadline."""
    try:
        try:
            with _opener().open(request, timeout=timeout) as response:
                box["result"] = (response.status,
                                 _read_until(response, deadline, cancelled).decode(
                                     "utf-8", "replace"), False)
        except urllib.error.HTTPError as exc:
            try:
                try:
                    text = _read_until(exc, deadline, cancelled).decode("utf-8", "replace")
                except _Deadline:
                    raise
                except Exception:  # noqa: BLE001
                    text = ""
            finally:
                exc.close()
            box["result"] = (exc.code, text, False)
    except _Deadline:
        box["result"] = (0, f"no response within {timeout}s", True)
    except RedirectRefused as exc:
        box["result"] = (0, str(exc), False)
    except Exception as exc:  # noqa: BLE001
        if _is_timeout(exc):
            box["result"] = (0, f"no response within {timeout}s", True)
        elif isinstance(getattr(exc, "reason", None), RedirectRefused):
            box["result"] = (0, str(exc.reason), False)
        else:
            box["result"] = (0, f"the request could not be made: {type(exc).__name__}", False)


def run_bounded(target, args: tuple, timeout: float, cancelled: threading.Event) -> bool:
    """Run `target(*args)` in a daemon thread for at most `timeout` seconds in all.

    Returns True if it finished in time. On overrun it sets `cancelled` and returns
    False; the abandoned thread is left to end on its own and nothing waits for it.
    """
    worker = threading.Thread(target=target, args=args, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        cancelled.set()
        return False
    return True


def send(method: str, url: str, *, realm_host: str, body: Optional[bytes] = None,
         accept: str = "application/json", content_type: Optional[str] = None,
         qbl_version: Optional[str] = None, timeout: int = DEFAULT_TIMEOUT
         ) -> Tuple[int, str, bool]:
    """One request. Returns `(status, text, timed_out)`; `status` is 0 with no answer.

    `timeout` bounds the whole exchange, body included, not each socket read: the
    request runs in a worker thread and a slow trickle is a timeout. Redirects are
    refused. The secret is read by `qb_auth.request_headers` for this request alone
    and goes straight into the request's headers.
    """
    extra = {"Accept": accept}
    if content_type:
        extra["Content-Type"] = content_type
    if qbl_version:
        extra["QBL-Version"] = str(qbl_version)
    headers = qb_auth.request_headers(realm_host, extra)
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    deadline = time.monotonic() + timeout
    cancelled = threading.Event()
    box: Dict[str, Any] = {}
    if not run_bounded(_exchange, (request, timeout, deadline, cancelled, box), timeout,
                       cancelled):
        return 0, f"no response within {timeout}s", True
    return box.get("result", (0, "the request could not be made: no result", False))


def create(text: str, *, realm_host: str, timeout: int = DEFAULT_TIMEOUT,
           qbl_version: Optional[str] = None) -> Outcome:
    """POST a solution. A hang is an outcome (`TIMEOUT`); the create may still finish."""
    status, body, timed_out = send(
        "POST", API_BASE, realm_host=realm_host, body=text.encode("utf-8"),
        content_type="application/x-yaml", qbl_version=qbl_version, timeout=timeout)
    if status == 0 and not timed_out:
        return Outcome(ERROR, detail=body)
    return parse_response(status, body, timed_out=timed_out)


def update(solution_id: str, text: str, *, realm_host: str, qbl_version: str,
           timeout: int = DEFAULT_TIMEOUT) -> Outcome:
    """PUT a solution, replacing it wholesale."""
    url = solution_url(solution_id)
    status, body, timed_out = send(
        "PUT", url, realm_host=realm_host,
        body=text.encode("utf-8"), content_type="application/x-yaml",
        qbl_version=qbl_version, timeout=timeout)
    if status == 0 and not timed_out:
        return Outcome(ERROR, detail=body)
    return parse_response(status, body, timed_out=timed_out, expect_solution_id=False,
                          success_outcome=UPDATED)


def export(solution_id: str, *, realm_host: str, qbl_version: str,
           timeout: int = DEFAULT_TIMEOUT) -> Tuple[int, str, bool]:
    """GET a solution as QBL. Read-only. Returns `(status, text, timed_out)`."""
    return send("GET", solution_url(solution_id), realm_host=realm_host,
                accept="application/x-yaml", qbl_version=qbl_version, timeout=timeout)


# --------------------------------------------------------------------------
# The relay: a call made by a Claude extension
# --------------------------------------------------------------------------

_STATUS_KEYS = ("http_status", "httpStatus", "status_code", "statusCode", "status")
_BODY_KEYS = ("body", "response", "json", "data", "result")
_SHA_KEYS = ("document_sha256", "submission_sha256", "sha256", "documentSha256")


def ingest_platform_response(result: Any, submitted_text: str) -> Outcome:
    """The `Outcome` for an extension's saved response, as if this Skill had called.

    `result` is the JSON the extension returned, unchanged. Accepted shapes: the
    Solutions API JSON itself, or a wrapper holding it under `body`/`response`
    with an HTTP status and a timeout flag beside it. When the extension reports
    a digest of what it sent, it must equal the digest of `submitted_text`; a
    response for different text is refused rather than recorded.
    """
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError as exc:
            raise RelayError("the saved response is not JSON") from exc
    if not isinstance(result, Mapping):
        raise RelayError("the saved response is not a JSON object")

    expected = sha256_text(submitted_text)
    digest_verified = False
    for key in _SHA_KEYS:
        reported = result.get(key)
        if isinstance(reported, str) and reported:
            if reported.lower() != expected:
                raise RelayError(
                    "the response reports a digest that is not the digest of the text "
                    "this Skill wrote, so it belongs to a different submission; "
                    "nothing was recorded")
            digest_verified = True
            break

    status = 0
    for key in _STATUS_KEYS:
        if isinstance(result.get(key), int) and not isinstance(result.get(key), bool):
            status = int(result[key])
            break
    timed_out = bool(result.get("timed_out") or result.get("timedOut")
                     or result.get("timeout") is True)

    body: Any = result
    for key in _BODY_KEYS:
        if isinstance(result.get(key), (Mapping, str)):
            body = result[key]
            break
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except ValueError:
            body = {}
    if timed_out:
        return parse_response(0, "", timed_out=True)
    if not status:
        status = 200 if (isinstance(body, Mapping) and body.get("solutionId")
                         and not body.get("errors")) else 400
    outcome = parse_response(status, json.dumps(body), timed_out=False)
    # A response with no digest is ledgered so its application can be cleaned up,
    # but nothing ties it to this submission, so it never unlocks an update.
    outcome.digest_verified = digest_verified
    return outcome


# --------------------------------------------------------------------------
# Quickbase's syntax check
# --------------------------------------------------------------------------

def _skill_version() -> str:
    try:
        text = (Path(__file__).resolve().parent.parent / "VERSION").read_text(
            encoding="utf-8").strip()
    except OSError:
        return "unknown"
    return text if re.fullmatch(r"[0-9A-Za-z.+-]{1,32}", text) else "unknown"


def _plt_finding(found: Any) -> Dict[str, Any]:
    """A `qblparser.syntax_check.Finding` as this Skill's finding shape (`PLT-<code>`)."""
    where = " ".join(part for part in (found.logical_id or "",
                                       f"line {found.line}" if found.line else "") if part)
    return {"Code": f"PLT-{found.code}",
            "Severity": "Warning" if found.severity == "warning" else "Error",
            "Problem": found.message, "Location": where,
            "Line": found.line, "Column": found.column}


def syntax_check(text: str, realm_host: str, timeout: int = DEFAULT_CHECK_TIMEOUT
                 ) -> CheckOutcome:
    """Ask Quickbase's syntax check about `text`. Changes nothing in the realm.

    The token is read from the credential store for this call alone, held in a
    local variable, sent as a header by the library, and dropped. It is never
    logged, returned, written or put in a message. `qb_auth.AuthError` is raised
    (and propagates) when no token can be read: nothing was sent.
    """
    headers = qb_auth.request_headers(realm_host)
    token = str(headers.get("Authorization", "")).split(" ", 1)[-1]
    del headers
    agent = f"quickbase-qbl-app-builder/{_skill_version()}"
    box: Dict[str, Any] = {}

    def work() -> None:
        try:
            box["result"] = qbl_syntax.check_detailed(
                text.encode("utf-8"), realm_host=realm_host, token=token, timeout=timeout,
                user_agent=agent)
        except BaseException as exc:  # noqa: BLE001 - re-raised below, in the caller's thread
            box["error"] = exc

    try:
        # `timeout` bounds the whole call, as it does for a create, not each socket read.
        if not run_bounded(work, (), timeout, threading.Event()):
            return CheckOutcome(CHECK_FAILED, detail=f"no answer within {timeout}s")
        if "error" in box:
            raise box["error"]
        result = box["result"]
    except qbl_syntax.SyntaxCheckCredentialError as exc:
        return CheckOutcome(CREDENTIAL_REFUSED, http=exc.status or 0,
                            detail=str(exc).replace(token, "[token]"))
    except qbl_syntax.SyntaxCheckError as exc:
        return CheckOutcome(CHECK_FAILED, detail=str(exc).replace(token, "[token]"))
    except Exception as exc:  # noqa: BLE001 - the message is not trusted to be free of the token
        return CheckOutcome(CHECK_FAILED, detail=f"the check could not be made: {type(exc).__name__}")
    finally:
        token = ""
    return CheckOutcome(CHECKED, http=result.status,
                        findings=[_plt_finding(f) for f in result.findings])


def _has_finding_keys(body: Any) -> bool:
    """Does the body itself (not a nested `description`) carry `errors` or `warnings`?"""
    return isinstance(body, Mapping) and ("errors" in body or "warnings" in body)


def _relay_findings(body: Any) -> Optional[List[Any]]:
    """Error and warning lines from a relayed body, or `None` if it holds none."""
    if not isinstance(body, Mapping):
        return None
    holder: Any = body
    if "errors" not in holder and "warnings" not in holder:
        holder = body.get("description")
        if isinstance(holder, str):
            try:
                holder = json.loads(holder)
            except ValueError:
                return None
        if isinstance(holder, list) and holder:
            holder = {"errors": holder}
        if not isinstance(holder, Mapping) or not ("errors" in holder or "warnings" in holder):
            return None
    out = []
    for key, severity in (("errors", "error"), ("warnings", "warning")):
        value = holder.get(key)
        items = [] if value is None else value if isinstance(value, (list, tuple)) else [value]
        out += [qbl_syntax.parse_finding(
            item if isinstance(item, str) else json.dumps(item, sort_keys=True, default=str),
            severity) for item in items]
    return out


def ingest_syntax_response(result: Any, submitted_text: str) -> CheckOutcome:
    """The `CheckOutcome` for a syntax-check answer saved by a Claude extension.

    `result` is the JSON the extension returned: the endpoint's own JSON, or a
    wrapper holding it under `body`/`response` beside an HTTP status. It must carry
    the digest of what the extension sent, and that must equal the digest of
    `submitted_text`. An answer with no digest, or another document's digest, is
    refused (`RelayError`): nothing else ties it to this document.
    """
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError as exc:
            raise RelayError("the saved response is not JSON") from exc
    if not isinstance(result, Mapping):
        raise RelayError("the saved response is not a JSON object")
    expected = qbl_syntax.submission_digest(submitted_text)
    reported = next((result[key] for key in _SHA_KEYS
                     if isinstance(result.get(key), str) and result.get(key)), "")
    if not reported:
        raise RelayError("the response carries no digest of the document that was checked, "
                         "so it cannot be tied to this document; nothing was recorded")
    if reported.lower() != expected:
        raise RelayError("the response reports a digest that is not the digest of the text "
                         "this Skill wrote, so it belongs to a different submission; "
                         "nothing was recorded")

    status = 0
    for key in _STATUS_KEYS + ("original_status", "originalStatus"):
        value = result.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            status = int(value)
            break
    body: Any = result
    for key in _BODY_KEYS:
        if isinstance(result.get(key), (Mapping, str)):
            body = result[key]
            break
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except ValueError:
            body = None   # not JSON: never an empty findings object
    if result.get("timed_out") or result.get("timedOut") or result.get("timeout") is True:
        return CheckOutcome(CHECK_FAILED, detail="the relayed check timed out",
                            digest_verified=True)
    # Only a body that carries `errors` or `warnings` (at the top level, or nested
    # under `description`) is an answer about the document. Anything else, an empty
    # object, a message, a gateway page, no status at all, is not one.
    found = _relay_findings(body)
    if status in (401, 403):
        found = None   # a refused credential, whatever the body holds
    elif found is not None and not found and status and not 200 <= status < 300:
        found = None   # an error status with no finding is not a clean answer
    if found is not None:
        return CheckOutcome(CHECKED, http=status, findings=[_plt_finding(f) for f in found],
                            digest_verified=True)
    description = ""
    if isinstance(body, Mapping):
        description = ": ".join(str(body[key]).strip() for key in ("message", "description")
                                if body.get(key) not in (None, ""))[:300]
    if status in (401, 403):
        return CheckOutcome(CREDENTIAL_REFUSED, http=status, digest_verified=True,
                            detail="the credential was refused" + (f" - {description}" if description else ""))
    if status >= 400 or (status and not 200 <= status < 300):
        return CheckOutcome(CHECK_FAILED, http=status, digest_verified=True,
                            detail=f"HTTP {status}" + (f": {description}" if description else ""))
    if not status:
        return CheckOutcome(CHECK_FAILED, digest_verified=True,
                            detail="the response carried no HTTP status and no findings, "
                                   "so it is not an answer about the document")
    return CheckOutcome(CHECK_FAILED, http=status, digest_verified=True,
                        detail="the response held no errors or warnings, so it is not an "
                               "answer about the document")
