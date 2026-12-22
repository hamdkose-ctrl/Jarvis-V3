"""Fail-closed acceptance policy, independent of the Windows hardware."""
import copy
import io
import runpy
import unittest
from pathlib import Path

runner = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "validate_windows.py"))
policy = runner["suite_policy"]


class AcceptancePolicyTests(unittest.TestCase):
    def setUp(self):
        ids = sorted(runner["REQUIRED_TESTS"] | {runner["EXPECTED_SKIP"]})
        self.summary = {"discovered": ids, "ran": len(ids), "skipped": [runner["EXPECTED_SKIP"]],
                        "failures": 0, "errors": 0, "expected_failures": 0,
                        "unexpected_successes": 0, "successful": True}

    def test_missing_or_skipped_csv_export_checks_cannot_pass_windows_acceptance(self):
        ids = (
            "test_desktop_export.DesktopExportTests.test_explicit_csv_export_uses_bound_source_and_verified_output",
            "test_desktop_export.DesktopExportTests.test_normal_csv_export_rejects_structured_reader_even_when_injected",
            "test_export_delivery.ExportDeliveryTests.test_semicolon_csv_preserves_decimal_comma_and_exact_cells",
            "test_export_delivery.ExportDeliveryTests.test_mixed_irregular_csv_never_guesses_a_delimiter_or_writes",
        )
        for test_id in ids:
            with self.subTest(test=test_id):
                missing = copy.deepcopy(self.summary)
                missing["discovered"] = [item for item in missing["discovered"] if item != test_id]
                missing["ran"] = len(missing["discovered"])
                self.assertEqual(policy(missing), "missing_or_unrun_tests")
                skipped = copy.deepcopy(self.summary)
                skipped["skipped"].append(test_id)
                self.assertEqual(policy(skipped), "unexpected_skip")

    def test_expected_platform_skip_only(self):
        self.assertIsNone(policy(self.summary))
        self.summary["skipped"].append(next(iter(runner["REQUIRED_TESTS"])))
        self.assertEqual(policy(self.summary), "unexpected_skip")

    def test_empty_missing_or_unrun_suite_cannot_pass(self):
        for ids, ran in [([], 0), (self.summary["discovered"][1:], self.summary["ran"] - 1),
                         (self.summary["discovered"], self.summary["ran"] - 1)]:
            with self.subTest(ran=ran):
                report = copy.deepcopy(self.summary)
                report.update(discovered=ids, ran=ran)
                self.assertEqual(policy(report), "missing_or_unrun_tests")

    def test_failed_and_expected_failure_cannot_pass(self):
        for key in ("failures", "errors", "expected_failures", "unexpected_successes"):
            with self.subTest(key=key):
                report = copy.deepcopy(self.summary)
                report[key] = 1
                self.assertEqual(policy(report), "test_failure")

    def test_malformed_report_cannot_pass(self):
        for key, value in (("ran", True), ("errors", -1), ("successful", "true"),
                           ("discovered", "tests"), ("skipped", [None])):
            with self.subTest(key=key):
                report = copy.deepcopy(self.summary)
                report[key] = value
                self.assertEqual(policy(report), "invalid_test_report")
        self.assertEqual(policy({}), "invalid_test_report")


    def test_timeout_reports_only_bounded_test_identity_and_state(self):
        import subprocess
        from unittest.mock import patch

        capture = (b"private path and source must not escape\n"
                   b"JARVIS_TEST_PROGRESS finished test_file.Fixture.test_first\n"
                   b"JARVIS_TEST_PROGRESS started test_file.Fixture.test_hung\n"
                   b"JARVIS_TEST_PROGRESS started ignored private string\n")
        for stream in (capture, capture.decode("ascii")):
            with self.subTest(type=type(stream)), patch.object(
                    subprocess, "run", side_effect=subprocess.TimeoutExpired(
                        ["synthetic"], 180, stderr=stream)):
                with self.assertRaises(runner["ValidationError"]) as error:
                    runner["command"](["synthetic"], Path("."), {}, 180, "tests")
                self.assertEqual(error.exception.exit_code, 124)
                self.assertEqual(error.exception.test_progress,
                                 {"test": "test_file.Fixture.test_hung", "state": "started"})

    def test_failure_diagnostics_are_actionable_without_private_text(self):
        class SyntheticTest(unittest.TestCase):
            def runTest(self):
                raise RuntimeError("private-input-must-not-be-published")

        result = unittest.TextTestRunner(stream=io.StringIO(),
                                         resultclass=runner["DiagnosticResult"]).run(
                                             SyntheticTest())
        self.assertFalse(result.wasSuccessful())
        self.assertEqual(len(result.diagnostics), 1)
        diagnostic = result.diagnostics[0]
        self.assertEqual(diagnostic["type"], "RuntimeError")
        self.assertTrue(diagnostic["test"].endswith(".SyntheticTest.runTest"))
        self.assertEqual(diagnostic["kind"], "error")
        self.assertTrue(diagnostic["frames"])
        self.assertNotIn("private-input-must-not-be-published", str(result.diagnostics))
        self.assertTrue(all(set(frame) == {"file", "line"} for frame in diagnostic["frames"]))
