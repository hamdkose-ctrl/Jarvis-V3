"""Bind a research model's structured draft to supplied source observations.

Domain validation only. No provider call, plan, permission, or persistence.
Citation roles and date roles are model interpretations, not verified facts.
The caller supplies only observations already admitted by the existing Core.
"""

from dataclasses import dataclass, field
from enum import StrEnum

from .request import require_text
from .web_evidence import PageObservation, SourceSpan, bind_excerpt


class CitationRole(StrEnum):
    SUPPORT = "support"
    CONTRADICTION = "contradiction"
    CONTEXT = "context"


class DateRole(StrEnum):
    PUBLICATION = "publication"
    EVENT = "event"


@dataclass(frozen=True, slots=True)
class ProposedCitation:
    role: CitationRole
    span: SourceSpan = field(repr=False)


@dataclass(frozen=True, slots=True)
class ProposedFinding:
    statement: str = field(repr=False)
    citations: tuple[ProposedCitation, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class ProposedDate:
    role: DateRole
    span: SourceSpan = field(repr=False)


@dataclass(frozen=True, slots=True)
class ResearchDraft:
    """Unaccepted domain proposal; empty findings never imply completed research."""

    findings: tuple[ProposedFinding, ...] = field(repr=False)
    dates: tuple[ProposedDate, ...] = field(repr=False)
    gaps: tuple[str, ...] = field(repr=False)
    queries: tuple[str, ...] = field(repr=False)


def _fields(value, names):
    if type(value) is not dict or value.keys() != set(names.split()):
        raise ValueError("invalid research draft fields")
    return value


def _items(value, limit):
    if type(value) is not list or len(value) > limit:
        raise ValueError("invalid research draft list")
    return value


def _text(value, limit):
    require_text(value, "research draft text")
    if len(value) > limit:
        raise ValueError("research draft text too long")
    return value


def _role(value, kind):
    if type(value) is not str:
        raise ValueError("invalid research role")
    return kind(value)


def _span(item, observations):
    fingerprint = item["fingerprint"]
    if type(fingerprint) is not str or fingerprint not in observations:
        raise ValueError("unknown research observation")
    return bind_excerpt(observations[fingerprint], item["start"], item["end"],
                        _text(item["quote"], 2000))


def bind_research_draft(payload: dict, observations: tuple[PageObservation, ...]) -> ResearchDraft:
    """Validate an already decoded domain payload against the exact input set.

    Bounds are per proposal, not limits on the total research task. The result
    carries gaps and proposed searches, never a completion flag. Neither an
    exact quote nor multiple distinct URLs establish relevance or independence.
    The existing model/wire boundary must check the envelope before calling.
    """
    if type(observations) is not tuple or not all(isinstance(item, PageObservation)
                                                 for item in observations):
        raise ValueError("invalid research observations")
    by_id = {item.fingerprint: item for item in observations}
    if len(by_id) != len(observations):
        raise ValueError("duplicate research observation")
    data = _fields(payload, "findings dates gaps queries")
    findings = []
    for raw in _items(data["findings"], 32):
        item = _fields(raw, "statement citations")
        citations = []
        seen = set()
        for raw_citation in _items(item["citations"], 16):
            citation = _fields(raw_citation, "role fingerprint start end quote")
            span = _span(citation, by_id)
            if span in seen:
                raise ValueError("duplicate finding citation")
            seen.add(span)
            citations.append(ProposedCitation(_role(citation["role"], CitationRole), span))
        if not citations:
            raise ValueError("finding has no observed citation")
        findings.append(ProposedFinding(_text(item["statement"], 2000), tuple(citations)))
    dates = []
    for raw in _items(data["dates"], 32):
        item = _fields(raw, "role fingerprint start end quote")
        proposed = ProposedDate(_role(item["role"], DateRole), _span(item, by_id))
        if proposed in dates:
            raise ValueError("duplicate proposed date")
        dates.append(proposed)
    gaps = tuple(_text(item, 1000) for item in _items(data["gaps"], 32))
    queries = tuple(_text(item, 500) for item in _items(data["queries"], 16))
    if not findings and not gaps:
        raise ValueError("empty research draft without stated gaps")
    return ResearchDraft(tuple(findings), tuple(dates), gaps, queries)
