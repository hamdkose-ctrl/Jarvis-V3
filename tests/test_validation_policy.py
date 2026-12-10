"""Fail-closed acceptance policy, independent of the Windows hardware."""
import copy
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
