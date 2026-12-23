"""Direct, read-only calculations over the table in the current written request."""

import asyncio
from collections import Counter
from decimal import Decimal
from hashlib import sha256
import json
import re

from jarvis.analysis.analysis_math import decode_table, evaluate_table_rows, render_evaluation
from jarvis.web.browser_session import read_public_research, require_research_urls
from jarvis.datapolicy import contains_secret
from jarvis.web.research_meaning import analysis_note, propose_meaning
from jarvis.web.research_sources import decode_sources, render_sources
from jarvis.capability import ArgumentSpec, Capability, CapabilityHub, EffectKind, Support, ValueKind
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.core import Instruction
from jarvis.decision import ActionProposal
from jarvis.request import ContextReference, RequestSource
from jarvis.runtime import EffectState, ResultStatus, RuntimeProblem, WorkerResult


WEIGHTED_ANALYSIS = Capability(
    "analysis.weighted_compare", "analysis", "analysis",
    "Weighted comparison. User JSON: zero args. Prose with complete inputs: draft (JSON text), "
    "preview only. Ask for missing inputs; never guess.",
    Support.SUPPORTED, (ArgumentSpec("draft", ValueKind.TEXT, required=False),),
    ValueKind.TEXT, EffectKind.READ_ONLY,
)
_PROPOSAL = ActionProposal(WEIGHTED_ANALYSIS.capability_id, ())
_WRITTEN_NUMBER = re.compile(r"(?<![\w.,])[-+−]?[0-9]{1,16}(?:[.,][0-9]{1,16})?(?!\w|[.,][0-9])")


def _current_text(request):
    if (request.source is not RequestSource.TEXT or request.context or not request.text
            or len(request.text) > 12_000):
        raise ValueError("analysis needs one current written request")
    return request.text.strip()


def _current_table(request):
    text = _current_text(request)
    pos = text.find("{")
    if pos < 0:
        raise ValueError("missing user analysis table")
    prefix, payload = text[:pos], text[pos:]
    if prefix.rstrip().endswith("\x60\x60\x60json") and payload.endswith("\x60\x60\x60"):
        payload = payload[:-3].rstrip()
    return payload


def with_weighted_analysis(catalog):
    def bind_input(request, proposal):
        if proposal.capability_id == WEIGHTED_ANALYSIS.capability_id:
            try:
                _current_text(request)
                if not proposal.arguments:
                    _current_table(request)
            except ValueError:
                return None
            return Instruction(request, proposal)
        return catalog.bind_input(request, proposal) if catalog.bind_input is not None else None
    entry = CatalogEntry(WEIGHTED_ANALYSIS.capability_id, "Weighted analysis", WEIGHTED_ANALYSIS.summary)
    return Catalog(CapabilityHub(catalog.hub.capabilities + (WEIGHTED_ANALYSIS,)),
                   catalog.entries + (entry,), bind_input)


def _research_plan(research):
    if (type(research) is not dict or research.keys() - {"urls", "topic", "explain"}
            or type(research.get("urls")) is not list or type(research.get("topic")) is not str
            or type(research.get("explain", False)) is not bool
            or not 0 < len(research["topic"].strip()) <= 100 or contains_secret(research["topic"])):
        raise ValueError("invalid analysis research request")
    urls = tuple(research["urls"])
    require_research_urls(urls)
    return urls, research["topic"], research.get("explain", False)


def _render_draft(request, proposal):
    text = _current_text(request)
    if (len(proposal.arguments) != 1
            or not WEIGHTED_ANALYSIS.arguments[0].accepts(proposal.arguments[0])
            or "{" in text or contains_secret(text)):
        raise ValueError("invalid prose analysis draft")
    raw = proposal.arguments[0].value.strip()
    checked = evaluate_table_rows(decode_table(raw))
    labels = [label for row in checked.criteria for label in (row.name, row.basis)]
    labels.extend(item.alternative.name for item in checked.alternatives)
    if any(re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", text) is None
           for label in labels):
        raise ValueError("draft label was not written")
    values = [row.weight for row in checked.criteria]
    values.extend(score for item in checked.alternatives for _, score in item.alternative.scores)
    written = Counter(Decimal(match[0].replace(",", ".").replace("−", "-"))
                      for match in _WRITTEN_NUMBER.finditer(text))
    if Counter(Decimal(value) for value in values) - written:
        raise ValueError("draft number was not written")
    # Literal matches cannot prove which score belongs to which option. A draft
    # is never an accepted input, and a bare confirmation cannot reuse it.
    return ("Tablo taslağı (henüz sonuç yok). Eşleştirmeleri kontrol et. "
            "Hesap için düzeltilmiş tabloyu mesaj olarak gönder.\n\n" + raw)


def _calculate(authorization):
    if authorization.capability != WEIGHTED_ANALYSIS or authorization.correlation is not None:
        raise ValueError("wrong read-only analysis authorization")
    if authorization.proposal != _PROPOSAL:
        return _render_draft(authorization.request, authorization.proposal), None
    table = decode_table(_current_table(authorization.request))
    plan = None
    if "research" in table:
        plan = _research_plan(table.pop("research"))
    return render_evaluation(evaluate_table_rows(table)), plan


def _decode_result(value):
    if type(value) is not str or len(value) > 30_000:
        raise ValueError("invalid analysis result")
    try:
        decoded = json.loads(value)
    except RecursionError as error:
        raise ValueError("invalid analysis result") from error
    if (type(decoded) is not dict or decoded.keys() != {"report", "sources"}
            or type(decoded["report"]) is not str or type(decoded["sources"]) not in (str, type(None))):
        raise ValueError("invalid analysis result fields")
    return decoded


async def render_analysis(authorization, value, *, hub, profile, route):
    result = _decode_result(value)
    if result["sources"] is None:
        return result["report"]
    table = decode_table(_current_table(authorization.request))
    urls, topic, explain = _research_plan(table["research"])
    sources = render_sources(result["sources"], urls)
    if explain:
        focus = await propose_meaning(hub, profile, authorization.request, route=route, topic=topic,
                                      observed=result["sources"], urls=urls, analysis=True)
        sources += "\n\n" + (analysis_note(focus) or "Yerel model yorumu doğrulanamadı.")
    return result["report"] + "\n\nKaynaklar bağlam içindir; puanları değiştirmez.\n" + sources


def _evidence(correlation, request, text):
    content = repr((correlation.attempt_id, request.request_id, _current_text(request), text))
    return (ContextReference("weighted_calculation", sha256(content.encode()).hexdigest()),)


class AnalysisWorker:
    async def run(self, authorization, *, correlation):
        try:
            report, plan = _calculate(authorization)
            sources = None
            if plan is not None:
                rows = await asyncio.to_thread(read_public_research, *plan[:2])
                sources = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
            value = json.dumps({"report": report, "sources": sources}, ensure_ascii=False, separators=(",", ":"))
        except (ValueError, OSError):
            return WorkerResult(correlation, WEIGHTED_ANALYSIS.capability_id, ResultStatus.FAILED,
                                EffectState.NONE, problem=RuntimeProblem("analysis_table_unverified"),
                                arguments=authorization.proposal.arguments)
        return WorkerResult(correlation, WEIGHTED_ANALYSIS.capability_id, ResultStatus.SUCCEEDED,
                            EffectState.NONE, value=value, arguments=authorization.proposal.arguments,
                            evidence=_evidence(correlation, authorization.request, value))

    @staticmethod
    def verify(authorization, result):
        try:
            report, plan = _calculate(authorization)
            decoded = _decode_result(result.value)
            if decoded["report"] != report:
                return False
            if plan is None:
                if decoded["sources"] is not None:
                    return False
            else:
                decode_sources(decoded["sources"], plan[0])
            return result.evidence == _evidence(result.correlation, authorization.request, result.value)
        except ValueError:
            return False
