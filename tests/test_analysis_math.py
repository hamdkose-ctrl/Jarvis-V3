from fractions import Fraction
import unittest

from jarvis.analysis.analysis_math import Alternative, Criterion, evaluate_alternatives, render_evaluation


class AnalysisMathTests(unittest.TestCase):
    def setUp(self):
        self.criteria = (
            Criterion("weight", "0 is heaviest, 1 is lightest", 3),
            Criterion("runtime", "0 is shortest, 1 is longest", 2),
        )

    def test_exact_weighted_comparison_prints_inputs_and_ties(self):
        first = Alternative("A", (("weight", 0.7), ("runtime", 0.4)))
        second = Alternative("B", (("runtime", 0.7), ("weight", 0.5)))
        value = evaluate_alternatives(self.criteria, (first, second))
        self.assertEqual(tuple(item.score for item in value.alternatives), (Fraction(29, 50),) * 2)
        output = render_evaluation(value)
        self.assertIn("29/50", output)
        self.assertIn("0 is heaviest, 1 is lightest", output)
        self.assertIn("varsay", output.lower())
        self.assertNotIn("kazanan", output.lower())

    def test_missing_input_never_defaults_to_zero(self):
        complete = Alternative("A", (("weight", 0.7), ("runtime", 0.4)))
        for partial in (Alternative("B", (("weight", 0.7),)),
                        Alternative("B", (("weight", 0.7), ("price", 0.4)))):
            with self.assertRaises(ValueError):
                evaluate_alternatives(self.criteria, (complete, partial))

    def test_invalid_scores_and_zero_total_weight_fail_closed(self):
        for bad in (True, float("nan"), float("inf"), -0.01, 1.01):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Alternative("A", (("weight", bad),))
        with self.assertRaises(ValueError):
            evaluate_alternatives((Criterion("w", "normalized", 0),),
                                  (Alternative("A", (("w", 0.5),)),))

    def test_close_scores_are_not_rounded_to_a_tie(self):
        values = tuple(Alternative(name, (("weight", number), ("runtime", 1)))
                       for name, number in (("A", 0.6), ("B", 0.60000001)))
        result = evaluate_alternatives(self.criteria, values)
        self.assertLess(result.alternatives[0].score, result.alternatives[1].score)
        self.assertNotEqual(str(result.alternatives[0].score), str(result.alternatives[1].score))

    def test_explicit_assumption_table_is_the_only_calculation_input(self):
        from jarvis.analysis.analysis_math import evaluate_table
        import json
        table = {"criteria": [{"name":"cost","basis":"lower cost scores higher","weight":3},
                              {"name":"runtime","basis":"longer runtime scores higher","weight":1}],
                 "alternatives":[{"name":"A","scores":{"cost":0.6,"runtime":1}},
                                 {"name":"B","scores":{"cost":0.8,"runtime":0.4}}]}
        result = evaluate_table(json.dumps(table))
        self.assertEqual(tuple(item.score for item in result.alternatives), (Fraction(7,10),) * 2)
        for invalid in (json.dumps(table).replace('"cost": 0.6', '"cost": 0.6, "cost": 1'),
                        json.dumps(table).replace('"weight": 3', '"weight": NaN'),
                        json.dumps(table).replace('"scores":', '"winner": true, "scores":', 1),
                        json.dumps(table).replace('lower cost scores higher', 'token=not-a-real-secret'),
                        "[" * 2000 + "]" * 2000):
            with self.subTest(invalid=invalid[:80]), self.assertRaises(ValueError):
                evaluate_table(invalid)
