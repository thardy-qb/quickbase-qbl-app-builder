#!/usr/bin/env python3
"""The client, ledger, update guards and create command, with no network and no credential store."""

from __future__ import annotations

import io
import json
import os
import socket
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import qb_common  # noqa: E402,F401  (puts the QBL library on sys.path)
import qb_auth  # noqa: E402
import qb_solutions  # noqa: E402
import qb_update  # noqa: E402
import cleanup_ledger  # noqa: E402
import build_qbl  # noqa: E402


class FakeKeystore:
    def __init__(self, secret=None, realm=None):
        self.secret, self.realm = secret, realm
        self.reads = 0
        self.writes = []

    def store_name(self):
        return "fake store"

    def read_secret(self, service, account):
        self.reads += 1
        return self.secret

    def exists(self, service, account):
        return self.secret is not None

    def describe(self, service, account):
        return (self.secret is not None, self.realm)

    def write(self, service, account, secret, realm):
        self.secret, self.realm = secret, realm
        self.writes.append((service, account, realm))
        return True

    def delete(self, service, account):
        self.secret = None
        return True


def patched_keystore(fake):
    return mock.patch.object(qb_auth, "_keystore", return_value=fake)


class AuthTests(unittest.TestCase):
    def test_a_bare_realm_gains_the_default_domain(self):
        realm = qb_auth.normalize_realm("MyRealm")
        self.assertEqual((realm.label, realm.host), ("myrealm", "myrealm.quickbase.com"))

    def test_a_full_host_is_kept(self):
        self.assertEqual(qb_auth.normalize_realm("example.quickbase.com").host,
                         "example.quickbase.com")

    def test_anything_that_is_not_a_hostname_is_refused_without_echo(self):
        for bad in ("", "https://example.quickbase.com", "a/b", "a b", "x:443", "-x", "a..b",
                    "tok_secret@x"):
            with self.assertRaises(qb_auth.AuthError) as caught:
                qb_auth.normalize_realm(bad)
            if bad:
                self.assertNotIn(bad, str(caught.exception))

    def test_the_environment_is_never_a_token_source(self):
        fake = FakeKeystore(secret=None)
        with patched_keystore(fake), mock.patch.dict(
                os.environ, {"QB_USER_TOKEN": "env-secret", "QUICKBASE_USER_TOKEN": "x"}):
            with self.assertRaises(qb_auth.AuthError):
                qb_auth.request_headers("r.example.com")

    def test_the_header_carries_the_stored_secret_and_the_full_host(self):
        fake = FakeKeystore(secret="stored-secret", realm="example.quickbase.com")
        with patched_keystore(fake):
            headers = qb_auth.request_headers("example.quickbase.com", {"Accept": "x"})
        self.assertEqual(headers["Authorization"], "QB-USER-TOKEN stored-secret")
        self.assertEqual(headers["QB-Realm-Hostname"], "example.quickbase.com")
        self.assertEqual(fake.reads, 1)

    def test_status_never_reads_the_secret(self):
        fake = FakeKeystore(secret="s", realm="demo")
        with patched_keystore(fake):
            info = qb_auth.status()
        self.assertEqual(fake.reads, 0)
        self.assertEqual(info["realm_host"], "demo.quickbase.com")

    def test_storing_writes_the_realm_with_the_token(self):
        fake = FakeKeystore()
        with patched_keystore(fake):
            realm = qb_auth.store_credentials("demo", "tok")
        self.assertEqual(realm.host, "demo.quickbase.com")
        self.assertEqual(fake.writes, [(qb_auth.SERVICE, qb_auth.ACCOUNT, "demo.quickbase.com")])

    def test_no_stored_realm_is_an_instruction(self):
        with patched_keystore(FakeKeystore()):
            with self.assertRaises(qb_auth.AuthError) as caught:
                qb_auth.stored_realm_host()
        self.assertIn("store_token.py", str(caught.exception))


class FakeResponse:
    def __init__(self, status, body):
        self.status, self._stream = status, io.BytesIO(body.encode())

    def read(self, size=-1):
        return self._stream.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class ClientTests(unittest.TestCase):
    def _create(self, urlopen):
        fake = FakeKeystore(secret="s3", realm="example.quickbase.com")
        with patched_keystore(fake), mock.patch("urllib.request.OpenerDirector.open", side_effect=urlopen):
            return qb_solutions.create("Version: 0.15\n", realm_host="example.quickbase.com",
                                       timeout=5), fake

    def test_200_with_a_solution_id_is_created(self):
        seen = {}

        def urlopen(request, timeout):
            seen.update(headers=dict(request.header_items()), method=request.get_method(),
                        url=request.full_url, timeout=timeout)
            return FakeResponse(200, json.dumps({"solutionId": "sol-1",
                                                 "apps": [{"id": "bapp12345"}]}))

        outcome, fake = self._create(urlopen)
        self.assertTrue(outcome.clean)
        self.assertEqual((outcome.solution_id, outcome.app_ids), ("sol-1", ["bapp12345"]))
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["url"], "https://api.quickbase.com/v1/solutions")
        self.assertEqual(seen["headers"]["Qb-realm-hostname"], "example.quickbase.com")
        self.assertEqual(seen["timeout"], 5)
        self.assertEqual(fake.reads, 1)

    def test_4xx_with_errors_is_rejected_and_findings_are_parsed(self):
        def urlopen(request, timeout):
            raise urllib.error.HTTPError(
                request.full_url, 400, "bad", {},
                io.BytesIO(json.dumps({
                    "errors": [{"code": "BadProperty", "message": "no such thing",
                                "logicalId": "$Table_X"}],
                    "warnings": ["careful"]}).encode()))

        outcome, _ = self._create(urlopen)
        self.assertEqual(outcome.outcome, qb_solutions.REJECTED)
        self.assertEqual((outcome.error_count, outcome.warning_count), (1, 1))
        self.assertEqual(outcome.findings[0]["Location"], "$Table_X")
        self.assertFalse(outcome.clean)

    def test_a_timeout_is_an_outcome_not_an_exception(self):
        def urlopen(request, timeout):
            raise socket.timeout("timed out")

        outcome, _ = self._create(urlopen)
        self.assertEqual(outcome.outcome, qb_solutions.TIMEOUT)

    def test_a_url_error_wrapping_a_timeout_is_a_timeout(self):
        def urlopen(request, timeout):
            raise urllib.error.URLError(socket.timeout("t"))

        outcome, _ = self._create(urlopen)
        self.assertEqual(outcome.outcome, qb_solutions.TIMEOUT)

    def test_unreadable_answers_are_errors(self):
        outcome, _ = self._create(lambda r, timeout: FakeResponse(200, "<html>"))
        self.assertEqual(outcome.outcome, qb_solutions.ERROR)

    def test_app_ids_are_read_where_the_platform_puts_them(self):
        # Response bodies in the shape the Solutions API returns.
        created = qb_solutions.parse_response(200, json.dumps({
            "alias": None, "solutionId": "00000000-0000-4000-8000-000000000001",
            "warnings": [], "createdResources": {
                "apps": {"$App_Event_Planner": "bexample1"}, "pipelines": {}}}))
        self.assertEqual((created.outcome, created.app_ids), ("CREATED", ["bexample1"]))
        updated = qb_solutions.parse_response(200, json.dumps({
            "solutionId": "00000000-0000-4000-8000-000000000001", "warnings": [],
            "resources": {"apps": {"$App_Event_Planner": "bexample1"}}}),
            expect_solution_id=False, success_outcome=qb_solutions.UPDATED)
        self.assertEqual((updated.outcome, updated.app_ids), ("UPDATED", ["bexample1"]))

    def test_a_resources_value_that_is_not_a_dbid_is_not_an_app_id(self):
        # It becomes part of a link, so only a dbid-shaped value is taken.
        outcome = qb_solutions.parse_response(200, json.dumps({
            "solutionId": "s", "createdResources": {
                "apps": {"$A": "https://evil.example/x", "$B": {"id": "x"}}}}))
        self.assertEqual(outcome.app_ids, [])

    def test_a_rejection_reads_the_errors_nested_under_description(self):
        # An HTTP 400 response body in the shape the Solutions API returns.
        body = ('{"message":"Bad Request","description":{"warnings":[],"errors":['
                '"BadProperty: SummarizeBy in $Chart_Orders_by_Month at '
                'Line 783, Column 33","BadProperty: Data in '
                '$Chart_Orders_by_Month at Line 781, Column 18"]}}')
        outcome = qb_solutions.parse_response(400, body)
        self.assertEqual((outcome.outcome, outcome.error_count), (qb_solutions.REJECTED, 2))
        first = outcome.findings[0]
        self.assertEqual((first["Code"], first["Location"]),
                         ("PLT-BadProperty", "$Chart_Orders_by_Month"))
        self.assertIn("SummarizeBy", first["Problem"])
        self.assertNotIn("Bad Request", [f["Problem"] for f in outcome.findings])

    def test_nested_warnings_are_read_too(self):
        outcome = qb_solutions.parse_response(200, json.dumps({
            "solutionId": "s", "description": {"warnings": ["careful"], "errors": []}}))
        self.assertEqual((outcome.outcome, outcome.warning_count), ("CREATED", 1))

    def test_a_400_whose_description_is_an_object_without_lists_keeps_the_message(self):
        outcome = qb_solutions.parse_response(400, json.dumps(
            {"message": "Bad Request", "description": {"other": 1}}))
        self.assertEqual(outcome.findings[0]["Problem"], "Bad Request")

    def test_the_message_naming_no_resource_gets_a_hint(self):
        outcome = qb_solutions.parse_response(400, json.dumps(
            {"errors": ["failure in creating one of the resources"]}))
        self.assertTrue(outcome.hints)


def _outcome(kind, solution="sol-1", apps=("bapp12345",), errors=0):
    findings = [{"Code": "PLT-X", "Severity": "Error", "Problem": "p"}] * errors
    return qb_solutions.Outcome(kind, http=200, solution_id=solution if kind == "CREATED" else "",
                                app_ids=list(apps) if kind == "CREATED" else [],
                                findings=findings)


HOST = "example.quickbase.com"


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.path = Path(self._t.name) / "qbl-cleanup.json"

    def tearDown(self):
        self._t.cleanup()

    def record(self, purpose, outcome, sha="a"):
        return cleanup_ledger.record(
            self.path, purpose=purpose, app_name="App", source_sha256=sha, sent_sha256=sha,
            realm_host=HOST, outcome=outcome)

    def test_a_created_deliverable_is_not_listed_but_one_that_timed_out_is(self):
        self.record("deliverable", _outcome("CREATED", "sol-1"))
        self.record("deliverable", _outcome("TIMEOUT"))
        pending = cleanup_ledger.to_delete(cleanup_ledger.load(self.path))
        self.assertEqual([e["outcome"] for e in pending], ["TIMEOUT"])

    def test_entries_carry_the_links_hashes_and_realm(self):
        entry = self.record("deliverable", _outcome("CREATED"), sha="abc")
        self.assertEqual(entry["links"], [f"https://{HOST}/nav/app/bapp12345"])
        self.assertEqual((entry["source_sha256"], entry["realm_host"], entry["outcome"]),
                         ("abc", HOST, "CREATED"))
        self.assertEqual(entry["purpose"], "deliverable")

    def test_new_code_writes_only_deliverable_and_update_entries(self):
        for old in ("attempt", "validation-copy", "probe"):
            with self.assertRaises(ValueError):
                self.record(old, _outcome("CREATED"))

    def test_an_older_ledger_is_read_and_its_entries_are_listed(self):
        def entry(i, purpose, outcome="CREATED", **kw):
            base = {"id": i, "time": f"2026-01-0{i}", "call": "POST create", "purpose": purpose,
                    "app_name": f"A{i}", "outcome": outcome, "solution_id": f"sol-{i}",
                    "app_ids": [f"bapp{i}"], "links": [f"https://{HOST}/nav/app/bapp{i}"],
                    "deleted_at": "", "note": "", "errors": 0, "warnings": 0}
            base.update(kw)
            return base

        cleanup_ledger.save(self.path, {"version": 1, "entries": [
            entry(1, "attempt"), entry(2, "validation-copy"), entry(3, "probe"),
            entry(4, "deliverable"), entry(5, "attempt", "TIMEOUT", solution_id="", app_ids=[],
                                           links=[])]})
        ledger = cleanup_ledger.load(self.path)
        self.assertEqual([e["id"] for e in cleanup_ledger.to_delete(ledger)], [5, 3, 2, 1])
        text = "\n".join(cleanup_ledger.cleanup_lines(ledger))
        for purpose in ("attempt", "validation-copy", "probe"):
            self.assertIn(purpose, text)
        # and it can still be added to
        new = self.record("deliverable", _outcome("CREATED", "sol-new"))
        self.assertEqual(new["id"], 6)
        self.assertEqual(cleanup_ledger.mark_deleted(self.path, "sol-2"), 1)

    def test_a_timeout_is_listed_with_the_note_and_a_rejection_is_not(self):
        timeout = self.record("deliverable", _outcome("TIMEOUT"))
        self.record("deliverable", _outcome("REJECTED"))
        self.assertIn("exact", timeout["note"])
        pending = cleanup_ledger.to_delete(cleanup_ledger.load(self.path))
        self.assertEqual([e["outcome"] for e in pending], ["TIMEOUT"])

    def test_the_list_is_newest_first_and_mark_deleted_removes_it(self):
        self.record("deliverable", _outcome("TIMEOUT"))
        self.record("deliverable", _outcome("TIMEOUT"))
        ledger = cleanup_ledger.load(self.path)
        self.assertEqual([e["id"] for e in cleanup_ledger.to_delete(ledger)], [2, 1])
        self.assertEqual(cleanup_ledger.mark_deleted(self.path, "#2"), 1)
        ledger = cleanup_ledger.load(self.path)
        self.assertEqual([e["id"] for e in cleanup_ledger.to_delete(ledger)], [1])
        self.assertIn("#1", "\n".join(cleanup_ledger.cleanup_lines(ledger)))

def _spec(extra_table=False, dashboards=0):
    from qblparser.generation import (AppSpec, DashboardSpec, DashboardWidgetSpec, FieldSpec,
                                      RelationshipSpec, ReportSpec, TableSpec)

    tables = [TableSpec("Clients", fields=[FieldSpec("Client Name")],
                        reports=[ReportSpec("All Clients", kind="Table")]),
              TableSpec("Projects", fields=[FieldSpec("Project Name")],
                        reports=[ReportSpec("All Projects", kind="Table")])]
    if extra_table:
        tables.append(TableSpec("Notes", fields=[FieldSpec("Note")]))
    return AppSpec(
        name="Tracker", tables=tables,
        relationships=[RelationshipSpec("Clients", "Projects")],
        dashboards=[DashboardSpec(f"D{i}", widgets=[DashboardWidgetSpec(
            kind="Table", title="t", table="Clients", report="All Clients", width=6)])
            for i in range(1, dashboards + 1)])


class UpdateTests(unittest.TestCase):
    def setUp(self):
        from qblparser.generation import compile_app

        self._t = tempfile.TemporaryDirectory()
        self.dir = Path(self._t.name)
        self.document = self.dir / "app.qbl.yaml"
        self.document.write_text(qb_common.document_yaml(compile_app(_spec())))
        self.deployed = self.dir / "current.qbl.yaml"
        self.deployed.write_text(qb_common.document_yaml(compile_app(_spec(extra_table=True))))
        self.ledger = self.dir / "qbl-cleanup.json"
        self.sha = qb_common.sha256_file(self.document)

    def tearDown(self):
        self._t.cleanup()

    def build_record(self, solution="sol-1", fetched=True):
        if fetched:
            qb_update.write_deployed_record(self.deployed, solution_id=solution,
                                            realm_host=HOST, qbl_version="0.15")
        qb_update.write_build_record(self.document, deployed=self.deployed)

    def guards(self, confirm="sol-1"):
        return qb_update.check_guards(solution_id="sol-1", confirm=confirm,
                                      document=self.document, ledger_path=self.ledger,
                                      realm_host=HOST)

    def test_it_refuses_without_a_matching_confirm(self):
        self.build_record()
        for bad in (None, "", "sol-2"):
            with self.assertRaises(qb_update.UpdateRefused) as caught:
                self.guards(bad)
            self.assertIn("--confirm", str(caught.exception))

    def test_it_refuses_a_document_not_built_with_deployed(self):
        qb_update.write_build_record(self.document, deployed=None)
        with self.assertRaises(qb_update.UpdateRefused) as caught:
            self.guards()
        self.assertIn("--deployed", str(caught.exception))

    def test_it_refuses_an_export_of_another_solution_or_one_not_fetched(self):
        self.build_record(solution="sol-other")
        with self.assertRaises(qb_update.UpdateRefused):
            self.guards()
        qb_update.deployed_record_path(self.deployed).unlink()
        qb_update.write_build_record(self.document, deployed=self.deployed)
        with self.assertRaises(qb_update.UpdateRefused):
            self.guards()

    def test_it_refuses_when_the_document_changed_after_the_build(self):
        self.build_record()
        self.document.write_text(self.document.read_text() + "\n# edited\n")
        with self.assertRaises(qb_update.UpdateRefused):
            self.guards()

    def test_every_guard_met_passes_and_the_preview_lists_what_is_deleted(self):
        self.build_record()
        checked = self.guards()
        rows = qb_update.deletion_preview(qb_common.load_document(str(self.document)),
                                          qb_common.load_document(str(checked.deployed_export)))
        self.assertTrue(any("Notes" in row["path"] for row in rows), rows)
        text = "\n".join(qb_update.preview_lines(rows))
        self.assertIn("deletes", text)

    def test_the_command_refuses_with_a_non_zero_exit(self):
        args = build_qbl.argparse.Namespace(
            solution_id="sol-1", document=str(self.document), confirm=None,
            ledger=str(self.ledger), realm=None, timeout=5, format="text")
        with mock.patch("sys.stderr"):
            self.assertNotEqual(build_qbl._update(args), 0)


class RelayTests(unittest.TestCase):
    TEXT = "Version: 0.15\nResources: {}\n"

    def test_a_wrapped_response_becomes_the_same_outcome_as_a_call(self):
        digest = qb_common.sha256_text(self.TEXT)
        outcome = qb_solutions.ingest_platform_response(
            {"http_status": 200, "timed_out": False, "sha256": digest,
             "body": {"solutionId": "sol-9", "apps": ["bapp99999"]}}, self.TEXT)
        self.assertTrue(outcome.clean)
        self.assertEqual((outcome.solution_id, outcome.app_ids), ("sol-9", ["bapp99999"]))

    def test_the_raw_api_json_is_accepted_unwrapped(self):
        rejected = qb_solutions.ingest_platform_response(
            {"errors": [{"message": "bad"}], "warnings": []}, self.TEXT)
        self.assertEqual(rejected.outcome, qb_solutions.REJECTED)

    def test_a_timeout_flag_is_a_timeout(self):
        outcome = qb_solutions.ingest_platform_response({"timedOut": True}, self.TEXT)
        self.assertEqual(outcome.outcome, qb_solutions.TIMEOUT)

    def test_a_digest_that_is_not_the_submissions_is_refused(self):
        with self.assertRaises(qb_solutions.RelayError):
            qb_solutions.ingest_platform_response(
                {"sha256": "0" * 64, "http_status": 200, "body": {"solutionId": "s"}}, self.TEXT)

    def test_a_response_that_is_not_json_is_refused(self):
        with self.assertRaises(qb_solutions.RelayError):
            qb_solutions.ingest_platform_response("not json", self.TEXT)


def _exported_shape(overrides=None):
    """A compiled app in the shape an export writes it: the name is a `!Var`.

    Every export hoists the application's name into `ParameterDefinitions` and
    may end in a `Parameters` document that overrides it. Read raw, the name is
    the mapping `{'Name': 'App_Name_1'}`.
    """
    from qblparser.generation import compile_app
    from qblparser.utils.qbl_tags import QBLTaggedMapping

    document = compile_app(_spec())
    document["ParameterDefinitions"] = {"App_Name_1": {
        "Type": "String", "Description": "Parameter for QB::Application-Name",
        "Value": "Tracker"}}
    _, app = qb_common.find_application(document)
    app["Properties"]["Name"] = QBLTaggedMapping({"Name": "App_Name_1"}).with_tag("Var")
    text = qb_common.document_yaml(document)
    if overrides:
        text += "---\nParameters:\n" + "".join(
            f"  {name}: {value}\n" for name, value in overrides.items())
    return text


class ExportedNameTests(unittest.TestCase):
    """The app name of an exported document is a `!Var`, not a string."""

    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.dir = Path(self._t.name)

    def tearDown(self):
        self._t.cleanup()

    def load(self, text):
        path = self.dir / "exported.qbl.yaml"
        path.write_text(text)
        return qb_common.load_document(str(path))

    def test_the_name_is_read_through_the_parameter(self):
        self.assertEqual(qb_common.application_name(self.load(_exported_shape())), "Tracker")

    def test_the_trailing_parameters_document_wins(self):
        document = self.load(_exported_shape({"App_Name_1": "Tracker-DEV"}))
        self.assertEqual(qb_common.application_name(document), "Tracker-DEV")

    def test_an_unresolvable_name_is_refused_rather_than_printed(self):
        text = _exported_shape().replace("App_Name_1:\n", "Other_Name:\n", 1)
        with self.assertRaises(qb_common.SkillInputError):
            qb_common.application_name(self.load(text))


def _check_outcome(*lines, state="CHECKED", http=200, detail=""):
    """A `CheckOutcome`; each line is `(severity, code, message, line)`."""
    findings = [{"Code": f"PLT-{code}", "Severity": sev, "Problem": msg,
                 "Location": f"$Table_X line {n}", "Line": n, "Column": 1}
                for sev, code, msg, n in lines]
    return qb_solutions.CheckOutcome(state, findings=findings, http=http, detail=detail)


class CreateCommandTests(unittest.TestCase):
    def setUp(self):
        from qblparser.generation import compile_app

        self._t = tempfile.TemporaryDirectory()
        self.dir = Path(self._t.name)
        self.document = self.dir / "app.qbl.yaml"
        self.document.write_text(qb_common.document_yaml(compile_app(_spec())))

    def tearDown(self):
        self._t.cleanup()

    def args(self, **kw):
        base = dict(document=str(self.document), no_platform_check=False,
                    write_submission=None, platform_response=None, submission=None,
                    ledger=str(self.dir / "qbl-cleanup.json"), realm=None, timeout=5,
                    format="json")
        base.update(kw)
        return build_qbl.argparse.Namespace(**base)

    def run_create(self, args, outcome, check=None):
        sent = {}

        def fake_create(text, realm_host, timeout):
            sent.update(text=text, realm=realm_host)
            return outcome

        check = check or mock.Mock(return_value=_check_outcome())
        with mock.patch.object(qb_auth, "stored_realm_host", return_value=HOST), \
                mock.patch.object(qb_solutions, "syntax_check", check), \
                mock.patch.object(qb_solutions, "create", side_effect=fake_create), \
                mock.patch("sys.stdout"):
            code = build_qbl._create(args)
        return code, sent, check

    def test_a_clean_create_is_one_deliverable_sent_unchanged(self):
        code, sent, check = self.run_create(self.args(), _outcome("CREATED"))
        self.assertEqual(code, 0)
        self.assertEqual(sent["text"], self.document.read_text())
        check.assert_called_once()
        entries = cleanup_ledger.load(self.dir / "qbl-cleanup.json")["entries"]
        self.assertEqual([e["purpose"] for e in entries], ["deliverable"])
        self.assertEqual(cleanup_ledger.to_delete(cleanup_ledger.load(self.dir / "qbl-cleanup.json")), [])

    def test_an_exported_document_is_sent_under_its_real_name(self):
        self.document.write_text(_exported_shape())
        code, sent, _ = self.run_create(self.args(), _outcome("CREATED"))
        self.assertEqual(code, 0)
        entry = cleanup_ledger.load(self.dir / "qbl-cleanup.json")["entries"][0]
        self.assertEqual(entry["app_name"], "Tracker")

    def test_errors_and_timeouts_exit_non_zero(self):
        for kind in ("REJECTED", "TIMEOUT"):
            code, _, _ = self.run_create(self.args(), _outcome(kind, errors=1))
            self.assertNotEqual(code, 0, kind)

    def test_a_document_failing_the_offline_gates_is_not_sent(self):
        broken = self.dir / "broken.qbl.yaml"
        broken.write_text(self.document.read_text().replace("QB::Field::", "QB::Fieldx::", 1))
        check = mock.Mock()
        with mock.patch.object(qb_solutions, "create") as create, \
                mock.patch.object(qb_solutions, "syntax_check", check), mock.patch("sys.stdout"):
            code = build_qbl._create(self.args(document=str(broken)))
        self.assertNotEqual(code, 0)
        create.assert_not_called()
        check.assert_not_called()

    def test_syntax_errors_send_nothing_and_leave_no_ledger_entry(self):
        check = mock.Mock(return_value=_check_outcome(("Error", "BadProperty", "KeyField", 95)))
        with mock.patch.object(qb_auth, "stored_realm_host", return_value=HOST), \
                mock.patch.object(qb_solutions, "syntax_check", check), \
                mock.patch.object(qb_solutions, "create") as create, \
                mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            code = build_qbl._create(self.args(format="text"))
        self.assertEqual(code, build_qbl.EXIT_FINDINGS)
        create.assert_not_called()
        self.assertIn("line 95", out.getvalue())
        self.assertIn("Nothing was sent", out.getvalue())
        self.assertFalse((self.dir / "qbl-cleanup.json").exists())

    def test_a_check_that_could_not_run_sends_nothing(self):
        for state in (qb_solutions.CHECK_FAILED, qb_solutions.CREDENTIAL_REFUSED):
            check = mock.Mock(return_value=_check_outcome(state=state, http=401, detail="x"))
            code, sent, _ = self.run_create(self.args(), _outcome("CREATED"), check=check)
            self.assertEqual(code, build_qbl.EXIT_INPUT, state)
            self.assertEqual(sent, {}, state)

    def test_no_platform_check_deploys_and_says_it_is_unchecked(self):
        check = mock.Mock()
        out = io.StringIO()
        with mock.patch.object(qb_auth, "stored_realm_host", return_value=HOST), \
                mock.patch.object(qb_solutions, "syntax_check", check), \
                mock.patch.object(qb_solutions, "create", return_value=_outcome("CREATED")), \
                mock.patch("sys.stdout", out):
            code = build_qbl._create(self.args(no_platform_check=True, format="text"))
        self.assertEqual(code, 0)
        check.assert_not_called()
        self.assertIn("unchecked by Quickbase", out.getvalue())

    def _no_stored_token(self):
        return mock.patch.object(qb_auth, "stored_realm_host",
                                 side_effect=qb_auth.AuthError("none"))

    def test_a_relayed_create_needs_a_recorded_clean_check_or_the_flag(self):
        submission = self.dir / "sub.yaml"
        with self._no_stored_token(), mock.patch("sys.stdout"):
            code = build_qbl._create(self.args(write_submission=str(submission), realm=HOST))
        self.assertNotEqual(code, 0)
        self.assertFalse(submission.exists())
        self.assertFalse((self.dir / "qbl-cleanup.json").exists())

    def _record_check(self, errors=0):
        qb_update.write_build_record(self.document, deployed=None, syntax_check={
            "state": "checked", "errors": errors, "warnings": 0, "realm_host": HOST,
            "digest": build_qbl.submission_digest(self.document.read_text())})

    def test_the_relay_round_trip_ledgers_the_extension_answer(self):
        self._record_check()
        submission = self.dir / "sub.yaml"
        with self._no_stored_token(), mock.patch("sys.stdout"):
            code = build_qbl._create(self.args(write_submission=str(submission), realm=HOST))
        self.assertEqual(code, 0)
        text = submission.read_text()
        response = self.dir / "resp.json"
        response.write_text(json.dumps({
            "http_status": 200, "sha256": qb_common.sha256_text(text),
            "body": {"solutionId": "sol-r", "apps": ["bapp55555"]}}))
        with mock.patch.object(qb_solutions, "create") as create, self._no_stored_token(), \
                mock.patch("sys.stdout"):
            code = build_qbl._create(self.args(platform_response=str(response),
                                               submission=str(submission), realm=HOST))
        create.assert_not_called()
        self.assertEqual(code, 0)
        entry = cleanup_ledger.load(self.dir / "qbl-cleanup.json")["entries"][0]
        self.assertEqual((entry["solution_id"], entry["realm_host"], entry["purpose"]),
                         ("sol-r", HOST, "deliverable"))

    def test_a_relay_response_for_another_submission_is_refused_and_not_ledgered(self):
        self._record_check()
        submission = self.dir / "sub.yaml"
        with self._no_stored_token(), mock.patch("sys.stdout"):
            build_qbl._create(self.args(write_submission=str(submission), realm=HOST))
        response = self.dir / "resp.json"
        response.write_text(json.dumps({"http_status": 200, "sha256": "0" * 64,
                                        "body": {"solutionId": "sol-r"}}))
        with self._no_stored_token(), mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            code = build_qbl._create(self.args(platform_response=str(response),
                                               submission=str(submission), realm=HOST))
        self.assertNotEqual(code, 0)
        entries = cleanup_ledger.load(self.dir / "qbl-cleanup.json")["entries"]
        self.assertEqual([e["outcome"] for e in entries], ["PENDING"])  # request may have gone


if __name__ == "__main__":
    unittest.main()
