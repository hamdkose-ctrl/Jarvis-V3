"""Exact weighted comparison of user-provided, normalized assumptions."""

from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
import json
from math import isfinite

from jarvis.datapolicy import contains_secret
from jarvis.request import require_text


type Scalar = int | float | Decimal


def _number(value: Scalar) -> Fraction:
    if type(value) is int:
        if abs(value) > 10**9:
            raise ValueError("numeric scalar exceeds analysis bounds")
        return Fraction(value)
    if type(value) is Decimal:
        if not value.is_finite() or value.copy_abs() > 10**9 or value.as_tuple().exponent < -16:
            raise ValueError("decimal scalar exceeds analysis bounds")
        return Fraction(0) if not value else Fraction(value)
    if type(value) is float and isfinite(value) and abs(value) <= 10**9:
        # Use the decimal spelling of the scalar, not its binary expansion.
        return Fraction(str(value))
    raise ValueError("expected a finite numeric scalar")


def _label(value, name, limit):
    require_text(value, name)
    if (value != value.strip() or len(value) > limit or not value.isprintable()
            or contains_secret(value)):
        raise ValueError("invalid analysis label")


def weighted_score(criteria: tuple[tuple[Scalar, Scalar], ...]) -> Fraction:
    """Weighted mean of explicitly normalized [0, 1] scores and nonnegative weights.

    The caller owns criteria, normalization and source/assumption validation.
    This function neither chooses alternatives nor compares raw unlike units.
    """
    if type(criteria) is not tuple or not criteria:
        raise ValueError("expected nonempty score/weight pairs")
    numerator = denominator = Fraction(0)
    for pair in criteria:
        if type(pair) is not tuple or len(pair) != 2:
            raise ValueError("expected score/weight pair")
        score, weight = map(_number, pair)
        if not 0 <= score <= 1 or weight < 0:
            raise ValueError("score or weight outside declared range")
        numerator += score * weight
        denominator += weight
    if denominator == 0:
        raise ValueError("positive total weight required")
    return numerator / denominator


@dataclass(frozen=True, slots=True)
class Criterion:
    name: str
    basis: str
    weight: Scalar

    def __post_init__(self):
        _label(self.name, "criterion name", 60)
        _label(self.basis, "normalization basis", 180)
        if _number(self.weight) < 0:
            raise ValueError("negative criterion weight")


@dataclass(frozen=True, slots=True)
class Alternative:
    name: str
    scores: tuple[tuple[str, Scalar], ...] = field(repr=False)

    def __post_init__(self):
        _label(self.name, "alternative name", 60)
        if type(self.scores) is not tuple:
            raise ValueError("expected named scores")
        names = set()
        for pair in self.scores:
            if type(pair) is not tuple or len(pair) != 2:
                raise ValueError("expected criterion name and score")
            name, score = pair
            require_text(name, "criterion name")
            if name in names or not 0 <= _number(score) <= 1:
                raise ValueError("duplicate or invalid score")
            names.add(name)


@dataclass(frozen=True, slots=True)
class AlternativeScore:
    alternative: Alternative = field(repr=False)
    score: Fraction


@dataclass(frozen=True, slots=True)
class Evaluation:
    criteria: tuple[Criterion, ...]
    alternatives: tuple[AlternativeScore, ...] = field(repr=False)


def evaluate_alternatives(criteria: tuple[Criterion, ...],
                          alternatives: tuple[Alternative, ...]) -> Evaluation:
    """Use identical named criteria for each alternative, retaining all inputs.

    Scores and normalization bases are explicitly supplied assumptions, not
    inferred from labels or certified by arithmetic. No automatic winner;
    equal scores remain equal and alternatives stay in input order.
    """
    if type(criteria) is not tuple or not 1 <= len(criteria) <= 10 or not all(
            isinstance(item, Criterion) for item in criteria):
        raise ValueError("expected nonempty criteria")
    names = {item.name for item in criteria}
    if len(names) != len(criteria):
        raise ValueError("duplicate criteria")
    if type(alternatives) is not tuple or not 2 <= len(alternatives) <= 10 or not all(
            isinstance(item, Alternative) for item in alternatives):
        raise ValueError("expected nonempty alternatives")
    if len({item.name for item in alternatives}) != len(alternatives):
        raise ValueError("duplicate alternatives")
    results = []
    for alternative in alternatives:
        scores = dict(alternative.scores)
        if scores.keys() != names:
            raise ValueError("alternatives must have the same criteria")
        score = weighted_score(tuple((scores[item.name], item.weight) for item in criteria))
        results.append(AlternativeScore(alternative, score))
    return Evaluation(criteria, tuple(results))


def render_evaluation(evaluation: Evaluation) -> str:
    """Display the original assumptions and exact, reproducible arithmetic."""
    if not isinstance(evaluation, Evaluation):
        raise ValueError("expected evaluated alternatives")
    # Recompute from input rather than rendering an independently supplied score.
    checked = evaluate_alternatives(evaluation.criteria, tuple(item.alternative for item in evaluation.alternatives))
    weights = [(item.name, _number(item.weight)) for item in checked.criteria]
    denominator = sum(weight for _, weight in weights)
    lines = [
        "A\u011f\u0131rl\u0131kl\u0131 kar\u015f\u0131la\u015ft\u0131rma",
        "Puanlar 0\u20131 \u00f6l\u00e7e\u011finde verilen varsay\u0131mlard\u0131r; kaynak do\u011frulamas\u0131 de\u011fildir.",
        "Hesap: her puan \u00d7 a\u011f\u0131rl\u0131k, toplam\u0131 toplam a\u011f\u0131rl\u0131\u011fa b\u00f6l.",
    ]
    for criterion in checked.criteria:
        lines.append(f"{criterion.name}: a\u011f\u0131rl\u0131k {_number(criterion.weight)}, \u00f6l\u00e7ek: {criterion.basis}")
    for item in checked.alternatives:
        scores = dict(item.alternative.scores)
        products = " + ".join(f"{_number(scores[name])} \u00d7 {weight}" for name, weight in weights)
        lines.append(f"{item.alternative.name}: ({products}) / {denominator} = {item.score}")
    return "\n".join(lines)


def _unique_table_object(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate analysis field")
    return fields


def _reject_table_constant(value):
    raise ValueError("nonfinite analysis number")


def decode_table(value: str) -> dict:
    """Decode explicit analysis input once without inventing values or defaults."""
    if type(value) is not str or not 0 < len(value) <= 12_000:
        raise ValueError("analysis table is missing or too large")
    try:
        table = json.loads(value, object_pairs_hook=_unique_table_object,
                           parse_float=Decimal, parse_constant=_reject_table_constant)
    except (ValueError, RecursionError, ArithmeticError):
        raise ValueError("invalid analysis table") from None
    if type(table) is not dict:
        raise ValueError("expected analysis object")
    return table


def evaluate_table(value: str) -> Evaluation:
    return evaluate_table_rows(decode_table(value))


def evaluate_table_rows(table: dict) -> Evaluation:
    if (type(table) is not dict or table.keys() != {"criteria", "alternatives"}
            or type(table["criteria"]) is not list or not 1 <= len(table["criteria"]) <= 10
            or type(table["alternatives"]) is not list or not 2 <= len(table["alternatives"]) <= 10):
        raise ValueError("explicit criteria and at least two alternatives required")
    criteria, alternatives = [], []
    for row in table["criteria"]:
        if type(row) is not dict or row.keys() != {"name", "basis", "weight"}:
            raise ValueError("invalid criterion row")
        criteria.append(Criterion(**row))
    for row in table["alternatives"]:
        if (type(row) is not dict or row.keys() != {"name", "scores"}
                or type(row["scores"]) is not dict or not 1 <= len(row["scores"]) <= len(criteria)):
            raise ValueError("invalid alternative row")
        alternatives.append(Alternative(row["name"], tuple(row["scores"].items())))
    return evaluate_alternatives(tuple(criteria), tuple(alternatives))
