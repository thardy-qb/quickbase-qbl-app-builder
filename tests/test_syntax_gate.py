#!/usr/bin/env python3
"""Gate 4, Quickbase's syntax check, in `check` and `build`. No network, no credential store."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import qb_common  # noqa: E402,F401
import qb_auth  # noqa: E402
import qb_solutions  # noqa: E402
import qb_update  # noqa: E402
import build_qbl  # noqa: E402
from test_builder import (FakeKeystore, FakeResponse, HOST, _check_outcome,  # noqa: E402
                          patched_keystore)

OPEN = "urllib.request.OpenerDirector.open"
SPEC_FILE = (
    "from qblparser.generation import AppSpec, TableSpec, FieldSpec, RequirementSpec, "
    "CriterionSpec\n"
    "SPEC = AppSpec(name='Gate', tables=[TableSpec('Things', fields=[FieldSpec('Name')])])\n")


def _ns(**kw):
    base = dict(format="json", no_platform_check=False, realm=None, timeout=5,
                write_submission=None, platform_response=None, submission=None,
                conformance_codes=None, deployed=None, rename=None, out=None)
    base.update(kw)
    return build_qbl.argparse.Namespace(**base)


class GateCase(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.dir = Path(self._t.name)
        self.spec = self.dir / "spec.py"
        self.spec.write_text(SPEC_FILE)
        self.out = self.dir / "app.qbl.yaml"
        self.keystore = FakeKeystore(secret="s3cret-token", realm=HOST)

    def tearDown(self):
        self._t.cleanup()

    def run_cmd(self, handler, *, check=None, keystore=None, **kw):
        args = _ns(spec=str(self.spec), out=str(self.out), **kw)
        out, err = io.StringIO(), io.StringIO()
        check = check if check is not None else mock.Mock(return_value=_check_outcome())
        with patched_keystore(keystore or self.keystore), \
                mock.patch.object(qb_solutions, "syntax_check", check), \
                mock.patch.object(qb_solutions, "create") as create, \
                mock.patch("sys.stdout", out), mock.patch("sys.stderr", err):
            code = handler(args)
        return code, out.getvalue(), check, create


class CheckAndBuildTests(GateCase):
    def test_the_gate_runs_with_a_token_and_reports_plt_findings_with_lines(self):
        check = mock.Mock(return_value=_check_outcome(
            ("Error", "BadProperty", "KeyField is not allowed", 95),
            ("Warning", "ExtraProperty", "Manager is ignored", 29)))
        code, out, check, create = self.run_cmd(build_qbl._check, check=check, format="text")
        self.assertEqual(code, build_qbl.EXIT_FINDINGS)
        check.assert_called_once()
        self.assertEqual(check.call_args[0][1], HOST)
        self.assertIn("PLT-BadProperty", out)
        self.assertIn("line 95", out)
        self.assertIn("PLT-ExtraProperty", out)
        create.assert_not_called()

    def test_json_output_carries_the_findings_with_line_numbers(self):
        check = mock.Mock(return_value=_check_outcome(("Error", "BadProperty", "x", 95)))
        code, out, *_ = self.run_cmd(build_qbl._check, check=check)
        payload = json.loads(out)
        self.assertEqual(payload["syntax_check_findings"][0]["Line"], 95)
        self.assertEqual(payload["gates"]["syntax_check"]["state"], "checked")
        self.assertTrue(payload["blocking"])

    def test_syntax_errors_block_build_and_nothing_is_written(self):
        check = mock.Mock(return_value=_check_outcome(("Error", "BadProperty", "x", 95)))
        code, out, *_ = self.run_cmd(build_qbl._build, check=check)
        self.assertEqual(code, build_qbl.EXIT_FINDINGS)
        self.assertFalse(self.out.exists())

    def test_a_clean_check_builds_and_the_checked_text_is_the_written_text(self):
        code, out, check, _ = self.run_cmd(build_qbl._build)
        self.assertEqual(code, 0)
        self.assertEqual(check.call_args[0][0], self.out.read_text())
        record = qb_update.read_json(qb_update.build_record_path(self.out))
        self.assertEqual(record["syntax_check"]["state"], "checked")
        self.assertEqual(record["syntax_check"]["errors"], 0)

    def test_without_a_token_the_gate_is_skipped_and_says_so_with_exit_zero(self):
        check = mock.Mock()
        code, out, check, _ = self.run_cmd(build_qbl._build, check=check,
                                           keystore=FakeKeystore(), format="text")
        self.assertEqual(code, 0)
        check.assert_not_called()
        self.assertIn("unchecked by Quickbase", out)
        self.assertIn("store_token.py", out)
        self.assertTrue(self.out.exists())

    def test_no_platform_check_skips_and_says_so(self):
        code, out, check, _ = self.run_cmd(build_qbl._check, no_platform_check=True,
                                           format="text")
        self.assertEqual(code, 0)
        check.assert_not_called()
        self.assertIn("--no-platform-check", out)
        self.assertIn("unchecked by Quickbase", out)

    def test_offline_errors_stop_before_anything_is_sent(self):
        self.spec.write_text(
            SPEC_FILE.replace("TableSpec('Things', fields=[FieldSpec('Name')])",
                              "TableSpec('Things', fields=[FieldSpec('N', 'Numeric::Formula', "
                              "formula='Len([N])')])"))
        code, out, check, _ = self.run_cmd(build_qbl._check)
        self.assertEqual(code, build_qbl.EXIT_FINDINGS)
        check.assert_not_called()

    def test_a_refused_credential_is_reported_without_the_token_and_exits_two(self):
        for http in (401, 403):
            check = mock.Mock(return_value=_check_outcome(
                state=qb_solutions.CREDENTIAL_REFUSED, http=http))
            code, out, *_ = self.run_cmd(build_qbl._build, check=check, format="text")
            self.assertEqual(code, build_qbl.EXIT_INPUT, http)
            self.assertIn(str(http), out)
            self.assertNotIn("s3cret-token", out)
            self.assertFalse(self.out.exists())

    def test_a_check_that_fails_to_answer_blocks_build_with_exit_two(self):
        check = mock.Mock(return_value=_check_outcome(state=qb_solutions.CHECK_FAILED,
                                                      detail="no response within 5s"))
        code, out, *_ = self.run_cmd(build_qbl._build, check=check, format="text")
        self.assertEqual(code, build_qbl.EXIT_INPUT)
        self.assertIn("could not run", out)
        self.assertFalse(self.out.exists())


class RelayTests(GateCase):
    def write(self, **kw):
        sub = self.dir / "sub.yaml"
        code, out, check, _ = self.run_cmd(
            build_qbl._build, keystore=FakeKeystore(), write_submission=str(sub), realm=HOST, **kw)
        return sub, code, check

    def respond(self, sub, body, **extra):
        resp = self.dir / "resp.json"
        resp.write_text(json.dumps({**extra, "body": body}))
        return resp

    def test_write_submission_writes_text_and_digest_and_sends_nothing(self):
        sub, code, check = self.write()
        self.assertEqual(code, 0)
        check.assert_not_called()
        meta = json.loads(Path(str(sub) + ".json").read_text())
        self.assertEqual(meta["digest"], build_qbl.submission_digest(sub.read_text()))
        self.assertFalse(self.out.exists())

    def test_a_matching_response_finishes_the_build(self):
        sub, *_ = self.write()
        resp = self.respond(sub, {"errors": [], "warnings": ["ExtraProperty: M in $App_X at "
                                                             "Line 29, Column 15"]},
                            sha256=build_qbl.submission_digest(sub.read_text()))
        code, out, check, _ = self.run_cmd(
            build_qbl._build, keystore=FakeKeystore(), platform_response=str(resp),
            submission=str(sub), realm=HOST, format="text")
        self.assertEqual(code, 0)
        self.assertIn("PLT-ExtraProperty", out)
        check.assert_not_called()
        record = qb_update.read_json(qb_update.build_record_path(self.out))
        self.assertTrue(record["syntax_check"]["relayed"])

    def test_relayed_errors_block_the_build(self):
        sub, *_ = self.write()
        resp = self.respond(sub, {"errors": ["BadProperty: KeyField in $Table_X at Line 95, "
                                             "Column 20"], "warnings": []},
                            sha256=build_qbl.submission_digest(sub.read_text()),
                            http_status=207)
        code, out, *_ = self.run_cmd(
            build_qbl._build, keystore=FakeKeystore(), platform_response=str(resp),
            submission=str(sub), realm=HOST, format="text")
        self.assertEqual(code, build_qbl.EXIT_FINDINGS)
        self.assertIn("line 95", out)
        self.assertFalse(self.out.exists())

    def test_a_digest_mismatch_or_missing_digest_is_refused(self):
        sub, *_ = self.write()
        for extra in ({"sha256": "0" * 64}, {}):
            resp = self.respond(sub, {"errors": [], "warnings": []}, **extra)
            with self.assertRaises(build_qbl.SkillInputError) as caught:
                self.run_cmd(build_qbl._build, keystore=FakeKeystore(),
                             platform_response=str(resp), submission=str(sub), realm=HOST)
            self.assertIn("refused", str(caught.exception))
            self.assertFalse(self.out.exists())

    def test_a_spec_that_changed_since_the_submission_is_refused(self):
        sub, *_ = self.write()
        resp = self.respond(sub, {"errors": [], "warnings": []},
                            sha256=build_qbl.submission_digest(sub.read_text()))
        self.spec.write_text(SPEC_FILE.replace("'Name'", "'Other'"))
        with self.assertRaises(build_qbl.SkillInputError):
            self.run_cmd(build_qbl._build, keystore=FakeKeystore(),
                         platform_response=str(resp), submission=str(sub), realm=HOST)

    def test_the_two_relay_steps_cannot_be_combined_or_mixed_with_the_flag(self):
        for kw in (dict(write_submission="a", platform_response="b"),
                   dict(no_platform_check=True, write_submission="a")):
            with self.assertRaises(build_qbl.SkillInputError):
                self.run_cmd(build_qbl._check, realm=HOST, **kw)


class ClientTests(unittest.TestCase):
    """`qb_solutions.syntax_check` with the HTTP layer patched out."""

    def call(self, response=None, error=None):
        seen = {}

        def urlopen(request, timeout):
            seen["headers"] = dict(request.header_items())
            seen["url"] = request.full_url
            if error:
                raise error
            return response

        keystore = FakeKeystore(secret="s3cret-token", realm=HOST)
        with patched_keystore(keystore), mock.patch(OPEN, side_effect=urlopen):
            outcome = qb_solutions.syntax_check("Version: 0.15\n", HOST)
        return outcome, seen, keystore

    def test_findings_become_plt_findings_with_lines_and_the_token_is_only_a_header(self):
        body = json.dumps({"warnings": [], "errors": [
            "BadProperty: KeyField in $Table_MyTable at Line 95, Column 20"]})
        outcome, seen, keystore = self.call(FakeResponse(207, body))
        self.assertEqual(outcome.state, qb_solutions.CHECKED)
        found = outcome.findings[0]
        self.assertEqual((found["Code"], found["Line"], found["Severity"]),
                         ("PLT-BadProperty", 95, "Error"))
        self.assertIn("line 95", found["Location"])
        self.assertTrue(seen["url"].endswith("/v1/solutions/syntaxcheck"))
        self.assertEqual(seen["headers"]["Authorization"], "QB-USER-TOKEN s3cret-token")
        self.assertTrue(seen["headers"]["User-agent"].startswith("quickbase-qbl-app-builder/"))
        self.assertEqual(keystore.reads, 1)
        self.assertNotIn("s3cret-token", json.dumps(outcome.as_dict()))

    def test_401_and_403_are_credential_refusals_without_the_token(self):
        for status in (401, 403):
            error = urllib.error.HTTPError(
                "u", status, "no", {}, io.BytesIO(
                    json.dumps({"message": "Unauthorized",
                                "description": "bad s3cret-token"}).encode()))
            outcome, *_ = self.call(error=error)
            self.assertEqual(outcome.state, qb_solutions.CREDENTIAL_REFUSED)
            self.assertEqual(outcome.http, status)
            self.assertNotIn("s3cret-token", json.dumps(outcome.as_dict()))

    def test_a_network_failure_is_check_failed_not_an_exception(self):
        outcome, *_ = self.call(error=urllib.error.URLError("s3cret-token unreachable"))
        self.assertEqual(outcome.state, qb_solutions.CHECK_FAILED)
        self.assertNotIn("s3cret-token", outcome.detail)

    def test_no_token_raises_before_any_request(self):
        with patched_keystore(FakeKeystore()), mock.patch(OPEN) as opened:
            with self.assertRaises(qb_auth.AuthError):
                qb_solutions.syntax_check("x\n", HOST)
        opened.assert_not_called()


class RelayedAnswerShapeTests(unittest.TestCase):
    """`ingest_syntax_response`: only a body with findings keys is an answer."""

    TEXT = "Version: 0.15\n"

    def ingest(self, **extra):
        return qb_solutions.ingest_syntax_response(
            {"sha256": build_qbl.submission_digest(self.TEXT), **extra}, self.TEXT)

    def assertNotAnAnswer(self, outcome, state=qb_solutions.CHECK_FAILED):
        self.assertEqual(outcome.state, state)
        self.assertFalse(outcome.clean)

    def test_a_body_with_errors_or_warnings_keys_is_checked_clean_when_both_are_empty(self):
        for body in ({"errors": [], "warnings": []}, {"errors": []}, {"warnings": []}):
            outcome = self.ingest(http_status=200, body=body)
            self.assertEqual(outcome.state, qb_solutions.CHECKED, body)
            self.assertTrue(outcome.clean)

    def test_findings_nested_under_description_are_read(self):
        for description in ({"errors": ["BadProperty: K in $T at Line 3, Column 1"]},
                            json.dumps({"errors": ["BadProperty: K in $T at Line 3, Column 1"]})):
            outcome = self.ingest(http_status=207,
                                  body={"message": "x", "description": description})
            self.assertEqual(outcome.state, qb_solutions.CHECKED)
            self.assertEqual(outcome.error_count, 1)

    def test_an_empty_object_is_not_an_answer(self):
        for status in ({}, {"http_status": 200}):
            self.assertNotAnAnswer(self.ingest(body={}, **status))

    def test_a_message_and_description_without_findings_is_not_an_answer(self):
        outcome = self.ingest(http_status=200, body={"message": "ok", "description": "fine"})
        self.assertNotAnAnswer(outcome)

    def test_a_non_json_string_body_is_never_an_empty_object(self):
        for status in ({}, {"http_status": 200}, {"http_status": 502}):
            outcome = self.ingest(body="<html>502</html>", **status)
            self.assertNotAnAnswer(outcome)

    def test_no_http_status_and_no_findings_fails(self):
        outcome = self.ingest(body={"something": "else"})
        self.assertNotAnAnswer(outcome)
        self.assertIn("no HTTP status", outcome.detail)

    def test_401_and_403_are_credential_failures(self):
        for status in (401, 403):
            for body in ({"message": "Unauthorized"}, "<html>denied</html>", {}):
                outcome = self.ingest(http_status=status, body=body)
                self.assertNotAnAnswer(outcome, qb_solutions.CREDENTIAL_REFUSED)

    def test_other_error_statuses_fail_the_check(self):
        for status in (400, 500, 502, 503):
            self.assertNotAnAnswer(self.ingest(http_status=status, body={"message": "bad"}))


class NonSuccessStatusTests(RelayedAnswerShapeTests):
    def test_401_and_403_with_empty_lists_are_credential_failures(self):
        for status in (401, 403):
            outcome = self.ingest(status=status, body={"errors": [], "warnings": []})
            self.assertNotAnAnswer(outcome, qb_solutions.CREDENTIAL_REFUSED)

    def test_other_error_statuses_with_no_finding_fail_the_check(self):
        for status, body in ((404, {"errors": None, "warnings": None}),
                             (500, {"errors": [], "warnings": []})):
            self.assertNotAnAnswer(self.ingest(status=status, body=body))

    def test_an_error_status_with_a_finding_is_checked(self):
        outcome = self.ingest(status=400, body={
            "errors": ["BadProperty: K in $T at Line 3, Column 1"], "warnings": []})
        self.assertEqual(outcome.state, qb_solutions.CHECKED)
        self.assertEqual(outcome.error_count, 1)


class SlowCheckTests(unittest.TestCase):
    def test_the_whole_check_is_bounded_and_the_token_is_not_reported(self):
        import threading

        release = threading.Event()

        def slow(*args, **kwargs):
            release.wait(10)

        keystore = FakeKeystore(secret="s3cret-token", realm=HOST)
        self.addCleanup(release.set)
        with patched_keystore(keystore), \
                mock.patch.object(qb_solutions.qbl_syntax, "check_detailed", slow):
            outcome = qb_solutions.syntax_check("Version: 0.15\n", HOST, timeout=1)
        self.assertEqual(outcome.state, qb_solutions.CHECK_FAILED)
        self.assertEqual(outcome.detail, "no answer within 1s")
        self.assertNotIn("s3cret-token", json.dumps(outcome.as_dict()))


class UncheckedFlagTests(GateCase):
    def payload(self, handler, **kw):
        code, out, check, create = self.run_cmd(handler, **kw)
        return code, json.loads(out)

    def test_a_clean_check_is_not_unchecked(self):
        code, payload = self.payload(build_qbl._build)
        self.assertEqual(code, 0)
        self.assertFalse(payload["unchecked"])
        self.assertTrue(payload["document_written"])

    def test_no_token_exits_zero_but_says_unchecked(self):
        code, payload = self.payload(build_qbl._build, keystore=FakeKeystore())
        self.assertEqual(code, 0)
        self.assertTrue(payload["unchecked"])
        self.assertTrue(payload["document_written"])

    def test_the_flag_exits_zero_but_says_unchecked_and_check_writes_nothing(self):
        code, payload = self.payload(build_qbl._check, no_platform_check=True)
        self.assertEqual(code, 0)
        self.assertTrue(payload["unchecked"])
        self.assertFalse(payload["document_written"])

    def test_a_relay_step_one_is_unchecked_and_wrote_no_document(self):
        code, payload = self.payload(build_qbl._build, keystore=FakeKeystore(),
                                     write_submission=str(self.dir / "sub.yaml"), realm=HOST)
        self.assertEqual(code, 0)
        self.assertTrue(payload["unchecked"])
        self.assertFalse(payload["document_written"])

    def test_a_blocked_build_wrote_nothing(self):
        check = mock.Mock(return_value=_check_outcome(("Error", "BadProperty", "x", 95)))
        _, payload = self.payload(build_qbl._build, check=check)
        self.assertFalse(payload["document_written"])
        self.assertFalse(payload["unchecked"])   # Quickbase answered: it found errors

    def test_the_text_output_carries_an_unchecked_line(self):
        _, out, *_ = self.run_cmd(build_qbl._build, keystore=FakeKeystore(), format="text")
        self.assertIn("UNCHECKED:", out)
        _, out, *_ = self.run_cmd(build_qbl._build, format="text")
        self.assertNotIn("UNCHECKED:", out)


class SelftestTests(unittest.TestCase):
    def test_selftest_passes_and_reads_no_credential(self):
        out = io.StringIO()
        keystore = FakeKeystore(secret="s3cret-token", realm=HOST)
        with patched_keystore(keystore), mock.patch("sys.stdout", out):
            code = build_qbl.main(["selftest"])
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(keystore.reads, 0)


if __name__ == "__main__":
    unittest.main()
