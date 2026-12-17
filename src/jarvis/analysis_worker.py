"""Direct, read-only calculations over the table in the current written request."""

from hashlib import sha256

from .analysis_math import evaluate_table, render_evaluation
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
    "(name and scores by criterion). Never supply missing values.",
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


def _calculate(authorization):
    if (authorization.capability != WEIGHTED_ANALYSIS or authorization.proposal != _PROPOSAL
            or authorization.correlation is not None):
        raise ValueError("wrong read-only analysis authorization")
    table = _current_table(authorization.request)
    return render_evaluation(evaluate_table(table))


def _evidence(correlation, request, text):
    content = repr((correlation.attempt_id, request.request_id, _current_table(request), text))
    return (ContextReference("weighted_calculation", sha256(content.encode()).hexdigest()),)


class AnalysisWorker:
    async def run(self, authorization, *, correlation):
        try:
            value = _calculate(authorization)
        except ValueError:
            return WorkerResult(correlation, WEIGHTED_ANALYSIS.capability_id, ResultStatus.FAILED,
                                EffectState.NONE, problem=RuntimeProblem("analysis_table_unverified"),
                                arguments=authorization.proposal.arguments)
        return WorkerResult(correlation, WEIGHTED_ANALYSIS.capability_id, ResultStatus.SUCCEEDED,
                            EffectState.NONE, value=value, evidence=_evidence(correlation, authorization.request, value))

    @staticmethod
    def verify(authorization, result):
        try:
            expected = _calculate(authorization)
        except ValueError:
            return False
        return result.value == expected and result.evidence == _evidence(
            result.correlation, authorization.request, expected)
