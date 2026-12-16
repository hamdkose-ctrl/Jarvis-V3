"""Deterministic analysis arithmetic; no interpretation, sources or authority.

The caller supplies comparable measurements and explicit assumptions. A
matching unit/basis is a structural prerequisite, not a claim that a source
is true. Fractions preserve the exact result until presentation; the model
must not calculate or silently round it. No automatic unit conversion.
"""

from dataclasses import dataclass, field
from fractions import Fraction
from math import isfinite

from .request import require_text


def _number(value: int | float) -> Fraction:
    if type(value) is int:
        return Fraction(value)
    if type(value) is float and isfinite(value):
        # Use the decimal spelling of the scalar, not its binary expansion.
        return Fraction(str(value))
    raise ValueError("expected a finite numeric scalar")


@dataclass(frozen=True, slots=True)
class Measurement:
    value: int | float = field(repr=False)
    unit: str
    basis: str
    period: str

    def __post_init__(self):
        _number(self.value)
        for name in ("unit", "basis", "period"):
            require_text(getattr(self, name), name)

    def exact(self) -> Fraction:
        return _number(self.value)


@dataclass(frozen=True, slots=True)
class Comparison:
    reference: Measurement = field(repr=False)
    candidate: Measurement = field(repr=False)
    difference: Fraction = field(repr=False)
    percent_change: Fraction | None = field(repr=False)


def _compatible(reference: Measurement, candidate: Measurement, *, across_periods: bool):
    if not isinstance(reference, Measurement) or not isinstance(candidate, Measurement):
        raise ValueError("expected measurements")
    if type(across_periods) is not bool:
        raise ValueError("expected explicit period comparison mode")
    if (reference.unit, reference.basis) != (candidate.unit, candidate.basis):
        raise ValueError("incompatible unit or measurement basis")
    if (reference.period != candidate.period) != across_periods:
        raise ValueError("incompatible comparison periods")


def compare(reference: Measurement, candidate: Measurement, *,
            across_periods: bool = False) -> Comparison:
    """Candidate minus reference. Across-period order is explicit, not inferred.

    Relative percentage change is undefined here for a nonpositive reference;
    an absolute difference still exists. Percentage-point units must be
    supplied explicitly by the caller, not inferred from a percent label.
    """
    _compatible(reference, candidate, across_periods=across_periods)
    base = reference.exact()
    delta = candidate.exact() - base
    return Comparison(reference, candidate, delta, delta * 100 / base if base > 0 else None)


def share_percent(part: Measurement, total: Measurement) -> Fraction:
    """Share of a positive total in the same unit, basis and period."""
    _compatible(total, part, across_periods=False)
    numerator, denominator = part.exact(), total.exact()
    if denominator <= 0 or not 0 <= numerator <= denominator:
        raise ValueError("undefined part/total share")
    return numerator * 100 / denominator


def weighted_score(criteria: tuple[tuple[int | float, int | float], ...]) -> Fraction:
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
    weight: int | float

    def __post_init__(self):
        require_text(self.name, "criterion name")
        require_text(self.basis, "normalization basis")
        if _number(self.weight) < 0:
            raise ValueError("negative criterion weight")


@dataclass(frozen=True, slots=True)
class Alternative:
    name: str
    scores: tuple[tuple[str, int | float], ...] = field(repr=False)

    def __post_init__(self):
        require_text(self.name, "alternative name")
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
    if type(criteria) is not tuple or not criteria or not all(
            isinstance(item, Criterion) for item in criteria):
        raise ValueError("expected nonempty criteria")
    names = {item.name for item in criteria}
    if len(names) != len(criteria):
        raise ValueError("duplicate criteria")
    if type(alternatives) is not tuple or not alternatives or not all(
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
