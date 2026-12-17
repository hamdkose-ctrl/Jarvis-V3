"""Direct, read-only calculations over the table in the current written request."""

import asyncio
from hashlib import sha256
import json

from .analysis_math import decode_table, evaluate_table_rows, render_evaluation
from .browser_session import read_public_research, require_research_urls
from .datapolicy import contains_secret
from .research_meaning import analysis_note, propose_meaning
from .research_sources import decode_sources, render_sources
from .capability import Capability, CapabilityHub, EffectKind, Support, ValueKind
from .catalog import Catalog, CatalogEntry
from .core import Instruction
from .decision import ActionProposal
from .request import ContextReference, RequestSource
from .runtime import EffectState, ResultStatus, RuntimeProblem, WorkerResult


WEIGHTED_ANALYSIS = Capability(
    "analysis.weighted_compare", "analysis", "analysis",
    "Recompute a weighted comparison from one user-written JSON table in the current request. "
    "Use zero tool arguments. The table needs criteria (name, basis, weight) and alternatives "
    "(name and scores by criterion). Optional research: two explicit public urls and a topic; explain is optional and only local. "
    "Sources add context only; never supply missing values.",
    Support.SUPPORTED, (), ValueKind.TEXT, EffectKind.READ_ONLY,
)
_PROPOSAL = ActionProposal(WEIGHTED_ANALYSIS.capability_id, ())


def _current_table(request):
    if request.source is not RequestSource.TEXT or request.context or not request.text:
        raise ValueError("analysis needs one current written table")
    text = request.text.strip()
    pos = text.find("{")
    if pos < 0:
        raise ValueError("missing user analysis table")
    prefix, payload = text[:pos], text[pos:]
    if prefix.rstrip().endswith("\x60\x60\x60json") and payload.endswith("\x60\x60\x60"):
        payload = payload[:-3].rstrip()
    return payload


def with_weighted_analysis(catalog):
    def bind_input(request, proposal):
        if proposal == _PROPOSAL:
            try:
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


def _calculate(authorization):
    if (authorization.capability != WEIGHTED_ANALYSIS or authorization.proposal != _PROPOSAL
            or authorization.correlation is not None):
        raise ValueError("wrong read-only analysis authorization")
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
    content = repr((correlation.attempt_id, request.request_id, _current_table(request), text))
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
                            EffectState.NONE, value=value, evidence=_evidence(correlation, authorization.request, value))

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
