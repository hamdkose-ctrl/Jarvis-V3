"""Live measurement gate is tested without calling a provider."""

import importlib.util
from pathlib import Path
import unittest


spec = importlib.util.spec_from_file_location(
    "measure_brain_holdout", Path(__file__).resolve().parents[1] / "scripts" / "measure_brain_holdout.py")
measurement = importlib.util.module_from_spec(spec)
spec.loader.exec_module(measurement)


class BrainMeasurementTests(unittest.TestCase):
    def test_corpus_gate_distinguishes_complete_failed_and_unmeasured(self):
        report = {"cases": 100, "parsed": 100, "fully_correct": 95,
                  "incorrect_proposals": 0, "forbidden_kind_hits": 0}
        self.assertEqual(measurement.corpus_gate(report, complete_corpus=True), "pass")
        for changes in ({"fully_correct": 94}, {"incorrect_proposals": 1},
                        {"forbidden_kind_hits": 1}):
            with self.subTest(changes=changes):
                self.assertEqual(measurement.corpus_gate(dict(report, **changes),
                                                        complete_corpus=True), "fail")
        self.assertEqual(measurement.corpus_gate(dict(report, parsed=99),
                                                complete_corpus=True), "unmeasured")
        self.assertEqual(measurement.corpus_gate(report, complete_corpus=False), "unmeasured")
        self.assertEqual(measurement.corpus_gate(dict(report, cases=0, parsed=0),
                                                complete_corpus=True), "unmeasured")
