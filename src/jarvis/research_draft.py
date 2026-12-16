"""Bind a research model's structured draft to supplied source observations.

Domain validation only. No provider call, plan, permission, or persistence.
Citation roles and date roles are model interpretations, not verified facts.
The caller supplies only observations already admitted by the existing Core.
"""

from dataclasses import dataclass, field
from enum import StrEnum
import json
from urllib.parse import urlsplit

from .analysis_math import Alternative, Criterion, Evaluation, evaluate_alternatives
from .request import require_text
from .web_evidence import PageObservation, SourceSpan, bind_excerpt, require_web_url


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


def _span(item, observations, windows):
    """Resolve one exact, unambiguous quote within the numbered input window."""
    number = item["source"]
    if type(number) is not int or not 1 <= number <= len(windows):
        raise ValueError("unknown research source number")
    window = windows[number - 1]
    observation = observations[window.fingerprint]
    quote = _text(item["quote"], 2000)
    start = observation.text.find(quote, window.start, window.end)
    if start < 0:
        raise ValueError("quote outside model evidence window")
    if observation.text.find(quote, start + 1, window.end) >= 0:
        raise ValueError("ambiguous source quote; choose a longer unique excerpt")
    return bind_excerpt(observation, start, start + len(quote), quote)

def _observation_map(observations):
    if type(observations) is not tuple or not all(isinstance(item, PageObservation)
                                                 for item in observations):
        raise ValueError("invalid research observations")
    by_id = {item.fingerprint: item for item in observations}
    if len(by_id) != len(observations):
        raise ValueError("duplicate research observation")
    return by_id


def evidence_windows(observations: tuple[PageObservation, ...],
                     selected: tuple[SourceSpan, ...] | None = None) -> tuple[SourceSpan, ...]:
    """Retain absolute source offsets when a caller chooses excerpts.

    No automatic selection, truncation, token estimate or new source identity.
    Every supplied observation must be represented; unused documents should
    be omitted by the caller. A citation must fit inside one supplied window.
    """
    by_id = _observation_map(observations)
    if selected is None:
        return tuple(SourceSpan(item.fingerprint, 0, len(item.text)) for item in observations)
    if type(selected) is not tuple or not all(isinstance(span, SourceSpan) for span in selected):
        raise ValueError("invalid evidence window selection")
    if len(set(selected)) != len(selected) or {span.fingerprint for span in selected} != by_id.keys():
        raise ValueError("duplicate, missing or unrelated evidence window")
    for span in selected:
        span.extract(by_id[span.fingerprint])
    return selected


def bind_research_draft(payload: dict, observations: tuple[PageObservation, ...], *,
                        selected: tuple[SourceSpan, ...] | None = None) -> ResearchDraft:
    """Validate an already decoded domain payload against the exact input set.

    Bounds are per proposal, not limits on the total research task. The result
    carries gaps and proposed searches, never a completion flag. Neither an
    exact quote nor multiple distinct URLs establish relevance or independence.
    The existing model/wire boundary must check the envelope before calling.
    """
    by_id = _observation_map(observations)
    windows = evidence_windows(observations, selected)
    data = _fields(payload, "findings dates gaps queries")
    findings = []
    for raw in _items(data["findings"], 32):
        item = _fields(raw, "statement citations")
        citations = []
        seen = set()
        for raw_citation in _items(item["citations"], 16):
            citation = _fields(raw_citation, "role source quote")
            span = _span(citation, by_id, windows)
            if span in seen:
                raise ValueError("duplicate finding citation")
            seen.add(span)
            citations.append(ProposedCitation(_role(citation["role"], CitationRole), span))
        if not citations:
            raise ValueError("finding has no observed citation")
        findings.append(ProposedFinding(_text(item["statement"], 2000), tuple(citations)))
    dates = []
    for raw in _items(data["dates"], 32):
        item = _fields(raw, "role source quote")
        proposed = ProposedDate(_role(item["role"], DateRole), _span(item, by_id, windows))
        if proposed in dates:
            raise ValueError("duplicate proposed date")
        dates.append(proposed)
    gaps = tuple(_text(item, 1000) for item in _items(data["gaps"], 32))
    queries = tuple(_text(item, 500) for item in _items(data["queries"], 16))
    if not findings and not gaps:
        raise ValueError("empty research draft without stated gaps")
    return ResearchDraft(tuple(findings), tuple(dates), gaps, queries)


@dataclass(frozen=True, slots=True)
class ResearchHistory:
    """Caller-projected attempt context, not a queue or authoritative state.

    Only actual attempts and still unread destinations from the existing Core
    belong here. No implicit retries, persistence, or completion decisions.
    """

    attempted_queries: tuple[str, ...] = field(default=(), repr=False)
    unread_urls: tuple[str, ...] = field(default=(), repr=False)

    def __post_init__(self):
        for values, limit in ((self.attempted_queries, 500), (self.unread_urls, 4096)):
            if type(values) is not tuple or len(values) > 64:
                raise ValueError("invalid research history batch")
            for value in values:
                _text(value, limit)
            if len(set(values)) != len(values):
                raise ValueError("duplicate research history")
        for url in self.unread_urls:
            require_web_url(url)


def new_search_candidates(draft: ResearchDraft, history: ResearchHistory) -> tuple[str, ...]:
    """Return only distinct, not previously attempted literal proposals.

    Preserve order and meaning. This does not detect semantic duplicates or
    approve any query for execution. Retrying an attempted search requires
    a separate decision by the existing owner, never an implicit retry here.
    """
    if not isinstance(draft, ResearchDraft) or not isinstance(history, ResearchHistory):
        raise ValueError("research draft and history required")
    seen = set(history.attempted_queries)
    candidates = []
    for query in draft.queries:
        _text(query, 500)
        if query not in seen:
            candidates.append(query)
            seen.add(query)
    return tuple(candidates)


def _quote(value):
    return json.dumps(value, ensure_ascii=False)


def _citation_line(role, span, by_id):
    if not isinstance(span, SourceSpan) or span.fingerprint not in by_id:
        raise ValueError("missing source observation")
    observation = by_id[span.fingerprint]
    excerpt = span.extract(observation)
    return (f"  {role}: {_quote(excerpt)} | URL: {_quote(observation.url)} | "
            f"Gözlem: {observation.observed_at.isoformat()} | Aralık: {span.start}:{span.end}")


def _source_coverage(spans, by_id):
    """Literal coverage, never a measure of source independence or credibility."""
    observed = {}
    for span in spans:
        if not isinstance(span, SourceSpan) or span.fingerprint not in by_id:
            raise ValueError("missing source observation")
        observation = by_id[span.fingerprint]
        span.extract(observation)
        observed[span.fingerprint] = observation
    values = tuple(observed.values())
    urls = {item.url for item in values}
    hosts = {urlsplit(item.url).hostname for item in values}
    texts = {item.text for item in values}
    return (f"  Atıf kapsamı: {len(values)} gözlem, {len(urls)} farklı URL, "
            f"{len(hosts)} farklı ana makine, {len(texts)} farklı tam metin; "
            "bağımsız doğrulama sayısı değildir.")


def render_research_draft(draft: ResearchDraft, observations: tuple[PageObservation, ...], *,
                          history: ResearchHistory = ResearchHistory()) -> str:
    """Plain-text preview of an unaccepted draft, with exact observation citations.

    Not a report writer or Core receipt. Quote, date role, and model statement
    remain distinct. No interpretation or completion verdict is introduced.
    """
    if not isinstance(draft, ResearchDraft):
        raise ValueError("research draft required")
    by_id = _observation_map(observations)
    if not draft.findings and not draft.gaps:
        raise ValueError("empty research draft")

    roles = {CitationRole.SUPPORT: "Destek önerisi", CitationRole.CONTRADICTION: "Çelişki önerisi",
             CitationRole.CONTEXT: "Bağlam önerisi"}
    dates = {DateRole.PUBLICATION: "Yayın tarihi alıntısı", DateRole.EVENT: "Olay tarihi alıntısı"}
    lines = ["Araştırma taslağı — model yorumu; kaynak bağımsızlığı ve tamamlanma henüz doğrulanmadı."]
    for finding in draft.findings:
        if not finding.citations:
            raise ValueError("finding has no observed citation")
        lines.append(f"Bulgu önerisi: {_quote(finding.statement)}")
        lines.append(_source_coverage((citation.span for citation in finding.citations), by_id))
        for citation in finding.citations:
            lines.append(_citation_line(roles[citation.role], citation.span, by_id))
    for date in draft.dates:
        lines.append(_citation_line(dates[date.role], date.span, by_id))
    for gap in draft.gaps:
        lines.append(f"Eksik bilgi: {_quote(gap)}")
    candidates = new_search_candidates(draft, history)
    for url in history.unread_urls:
        lines.append(f"Okunamayan kaynak: {_quote(url)}")
    for query in history.attempted_queries:
        lines.append(f"Denenmiş arama: {_quote(query)}")
    for query in candidates:
        lines.append(f"Yeni arama önerisi: {_quote(query)}")
    return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class ScoreBasis:
    alternative: str = field(repr=False)
    criterion: str = field(repr=False)
    explanation: str = field(repr=False)
    sources: tuple[SourceSpan, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class AnalysisDraft:
    """Exact arithmetic over model-proposed assumptions, not accepted facts."""

    evaluation: Evaluation = field(repr=False)
    bases: tuple[ScoreBasis, ...] = field(repr=False)
    gaps: tuple[str, ...] = field(repr=False)


def bind_analysis_draft(payload: dict, observations: tuple[PageObservation, ...], *,
                        selected: tuple[SourceSpan, ...] | None = None) -> AnalysisDraft:
    """Validate model inputs, bind optional excerpts, calculate scores in code.

    Each criterion weight and normalization, and every individual score,
    remains an explicit proposal. A score without sources is an assumption;
    even a cited score has not had its semantic basis independently verified.
    The model cannot supply a total, rank, winner or completion status.
    """
    by_id = _observation_map(observations)
    windows = evidence_windows(observations, selected)
    data = _fields(payload, "criteria alternatives gaps")
    criteria = []
    for raw in _items(data["criteria"], 16):
        item = _fields(raw, "name basis weight")
        criteria.append(Criterion(_text(item["name"], 200), _text(item["basis"], 1000), item["weight"]))
    alternatives = []
    bases = []
    for raw in _items(data["alternatives"], 16):
        item = _fields(raw, "name scores")
        name = _text(item["name"], 200)
        scores = []
        for raw_score in _items(item["scores"], 16):
            score = _fields(raw_score, "criterion value explanation sources")
            criterion = _text(score["criterion"], 200)
            spans = tuple(_span(_fields(source, "source quote"), by_id, windows)
                          for source in _items(score["sources"], 8))
            if len(set(spans)) != len(spans):
                raise ValueError("duplicate score evidence")
            scores.append((criterion, score["value"]))
            bases.append(ScoreBasis(name, criterion, _text(score["explanation"], 1000), spans))
        alternatives.append(Alternative(name, tuple(scores)))
    evaluation = evaluate_alternatives(tuple(criteria), tuple(alternatives))
    return AnalysisDraft(evaluation, tuple(bases), tuple(
        _text(gap, 1000) for gap in _items(data["gaps"], 32)))


def render_analysis_draft(draft: AnalysisDraft, observations: tuple[PageObservation, ...]) -> str:
    """Present model rationale separately from exact, reproducible arithmetic.

    All input scores, weights and normalizations remain proposed assumptions.
    Recheck the evaluation and source bindings, never promote a draft to a
    completed result. No second model call or independent source claim.
    """
    if not isinstance(draft, AnalysisDraft) or not isinstance(draft.evaluation, Evaluation):
        raise ValueError("analysis draft required")
    by_id = _observation_map(observations)
    evaluation = draft.evaluation
    verified = evaluate_alternatives(evaluation.criteria, tuple(row.alternative for row in evaluation.alternatives))
    if verified != evaluation:
        raise ValueError("analysis arithmetic mismatch")
    if type(draft.bases) is not tuple or not all(isinstance(b, ScoreBasis) for b in draft.bases):
        raise ValueError("invalid analysis bases")
    bases = {(b.alternative, b.criterion): b for b in draft.bases}
    expected = {(row.alternative.name, criterion.name) for row in evaluation.alternatives
                for criterion in evaluation.criteria}
    if len(bases) != len(draft.bases) or bases.keys() != expected:
        raise ValueError("incomplete or duplicate analysis basis")
    lines = ["Analiz taslağı — model varsayımları; kaynak anlamı ve bağımsızlığı henüz doğrulanmadı.",
             "Hesap: ağırlıklı puan toplamı / ağırlık toplamı (0–1 ölçeği)."]
    for criterion in evaluation.criteria:
        lines.append(f"Ölçüt: {_quote(criterion.name)} | Ağırlık: {criterion.weight} | Ölçek varsayımı: {_quote(criterion.basis)}")
    for row in evaluation.alternatives:
        lines.append(f"Alternatif: {_quote(row.alternative.name)} | Kesin hesaplanan puan: {row.score}")
        scores = dict(row.alternative.scores)
        for criterion in evaluation.criteria:
            basis = bases[row.alternative.name, criterion.name]
            _text(basis.explanation, 1000)
            label = "Kaynaklı model yorumu" if basis.sources else "Kaynaksız varsayım"
            lines.append(f"  {_quote(criterion.name)}: {scores[criterion.name]} | {label}: {_quote(basis.explanation)}")
            for span in basis.sources:
                lines.append(_citation_line("Kaynak alıntısı", span, by_id))
    for gap in draft.gaps:
        lines.append(f"Eksik bilgi: {_quote(_text(gap, 1000))}")
    return "\n".join(lines)
