import unittest
from fractions import Fraction

from jarvis.analysis_math import (Alternative, Criterion, Measurement, compare,
                                  evaluate_alternatives, share_percent, weighted_score)


def measurement(value, unit="TRY", basis="same basket", period="2026-12"):
    return Measurement(value, unit, basis, period)


class AnalysisMathTests(unittest.TestCase):
    def test_decimal_spelling_preserves_exact_difference(self):
        result = compare(measurement(0.1), measurement(0.3))
        self.assertEqual(result.difference, Fraction(1, 5))
        self.assertEqual(result.percent_change, 200)
        self.assertEqual(result.reference.value, 0.1)
        self.assertEqual(result.candidate.value, 0.3)

    def test_nonpositive_reference_does_not_invent_percent(self):
        for base, value, difference in ((0, 3, 3), (-4, -1, 3), (-4, 1, 5)):
            with self.subTest(base=base, value=value):
                result = compare(measurement(base), measurement(value))
                self.assertEqual(result.difference, difference)
                self.assertIsNone(result.percent_change)

    def test_exact_nonterminating_percentage(self):
        result = compare(measurement(3), measurement(4))
        self.assertEqual(result.difference, 1)
        self.assertEqual(result.percent_change, Fraction(100, 3))
        self.assertEqual(compare(measurement(4), measurement(3)).percent_change, -25)

    def test_requires_matching_units_and_basis(self):
        for other in (measurement(2, unit="USD"), measurement(2, basis="different basket")):
            with self.subTest(other=other), self.assertRaises(ValueError):
                compare(measurement(1), other)

    def test_period_change_requires_explicit_mode_and_keeps_order(self):
        before, after = measurement(10, period="2025"), measurement(12, period="2026")
        with self.assertRaises(ValueError):
            compare(before, after)
        self.assertEqual(compare(before, after, across_periods=True).percent_change, 20)
        self.assertEqual(compare(after, before, across_periods=True).percent_change, Fraction(-50, 3))
        with self.assertRaises(ValueError):
            compare(before, before, across_periods=True)
        with self.assertRaises(ValueError):
            compare(before, after, across_periods=1)

    def test_nonfinite_boolean_or_missing_metadata_rejected(self):
        for invalid in (True, float("nan"), float("inf"), -float("inf"), "10", None):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                measurement(invalid)
        for kwargs in ({"unit": " "}, {"basis": ""}, {"period": None}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                measurement(1, **kwargs)

    def test_share_exact_and_boundaries(self):
        self.assertEqual(share_percent(measurement(1), measurement(3)), Fraction(100, 3))
        self.assertEqual(share_percent(measurement(0), measurement(3)), 0)
        self.assertEqual(share_percent(measurement(3), measurement(3)), 100)
        for part, total in ((1, 0), (0, 0), (-1, 2), (3, 2), (0, -2)):
            with self.subTest(part=part, total=total), self.assertRaises(ValueError):
                share_percent(measurement(part), measurement(total))
        with self.assertRaises(ValueError):
            share_percent(measurement(1), measurement(2, period="2025"))
        with self.assertRaises(ValueError):
            share_percent(measurement(1), measurement(2, unit="USD"))

    def test_weighted_scores_exact_without_implicit_normalization(self):
        self.assertEqual(weighted_score(((0.1, 2), (0.7, 1))), Fraction(3, 10))
        self.assertEqual(weighted_score(((0, 0), (1, 5))), 1)
        self.assertEqual(weighted_score(((0, 5), (1, 0))), 0)
        for criteria in ((), ((1, 0),), ((1.1, 1),), ((-0.1, 1),), ((1, -1),),
                         ((True, 1),), ((1, float("inf")),), ((1,),), [(1, 1)]):
            with self.subTest(criteria=criteria), self.assertRaises(ValueError):
                weighted_score(criteria)

    def test_large_integer_values_are_not_coerced_to_float(self):
        reference = 10 ** 100
        result = compare(measurement(reference), measurement(reference + 1))
        self.assertEqual(result.difference, 1)
        self.assertEqual(result.percent_change, Fraction(100, reference))


class AlternativeTests(unittest.TestCase):
    def test_exact_common_criteria_scores_preserve_order_and_ties(self):
        criteria = (Criterion("fiyat", "0 pahalı, 1 ucuz", 2), Criterion("kalite", "0 düşük, 1 yüksek", 1))
        a = Alternative("A", (("kalite", 0.7), ("fiyat", 0.1)))
        b = Alternative("B", (("fiyat", 0.3), ("kalite", 0.3)))
        c = Alternative("C", (("fiyat", 0.9), ("kalite", 0.9)))
        result = evaluate_alternatives(criteria, (a, c, b))
        self.assertEqual(result.criteria, criteria)
        self.assertEqual(tuple(r.alternative for r in result.alternatives), (a, c, b))
        self.assertEqual(tuple(r.score for r in result.alternatives),
                         (Fraction(3, 10), Fraction(9, 10), Fraction(3, 10)))

    def test_missing_extra_duplicate_criteria_and_zero_weights(self):
        c = Criterion("fiyat", "0 pahalı, 1 ucuz", 1)
        a = Alternative("A", (("fiyat", 0.2),))
        for criteria, alternatives in (((c, c), (a,)), ((c,), (a, a)),
                                       ((c,), (Alternative("B", ()),)),
                                       ((c,), (Alternative("B", (("fiyat", 1), ("kalite", 1))),)),
                                       ((Criterion("fiyat", "varsayım", 0),), (a,))):
            with self.subTest(criteria=criteria), self.assertRaises(ValueError):
                evaluate_alternatives(criteria, alternatives)
        with self.assertRaises(ValueError):
            Alternative("A", (("fiyat", 0.1), ("fiyat", 0.2)))

    def test_invalid_weight_and_score_rejected(self):
        for weight in (-1, True, float("inf")):
            with self.subTest(weight=weight), self.assertRaises(ValueError):
                Criterion("fiyat", "varsayım", weight)
        for score in (-0.1, 1.1, True, float("nan")):
            with self.subTest(score=score), self.assertRaises(ValueError):
                Alternative("A", (("fiyat", score),))
        with self.assertRaises(ValueError):
            Criterion("fiyat", " ", 1)


if __name__ == "__main__":
    unittest.main()
