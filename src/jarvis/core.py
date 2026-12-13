"""One Core authority: it decides whether a proposal may act, and nothing else.

Brain and expert output is a proposal, never permission. Core validation reads the
trusted Request, the same Catalog every other component reads, and the profile scope.
It never executes an effect; 05.4 adds the typed Worker call behind this verdict.
"""

from dataclasses import dataclass, field
from enum import StrEnum

from .capability import Capability, EffectKind
from .datapolicy import DataSource, Payload, evaluate
from .decision import ActionProposal, BrainDecision, DecisionKind, GoalRelation, TaskShape
from .level_evidence import binds_level_target, requested_percent
from .request import Request, RequestSource, require_text


class Refusal(StrEnum):
    NOT_A_TASK = "not_a_task"
    MISSING_ACTION = "missing_action"
    MISSING_DATA = "missing_data"
    UNKNOWN_CAPABILITY = "unknown_capability"
    UNSUPPORTED_CAPABILITY = "unsupported_capability"
    OWNER_MISMATCH = "owner_mismatch"
    INVALID_ARGUMENTS = "invalid_arguments"
    SCOPE_MISMATCH = "scope_mismatch"
    UNVERIFIED_LOCAL_CONTROL = "unverified_local_control"
    DATA_POLICY = "data_policy"


UNTRUSTED_PROPOSAL = "Brain önerisi yetki değildir; hiçbir eylem yürütülmedi."

class Risk(StrEnum):
    READ = "read"
    LOCAL_CHANGE = "local_change"
    EXTERNAL = "external"


@dataclass(frozen=True, slots=True)
class TrustedScope:
    """Who is asking, as the local runtime knows it - never from the model."""

    profile_id: str
    session_id: str
    owner_id: str = "local"

    def __post_init__(self) -> None:
        require_text(self.profile_id, "profile id")
        require_text(self.session_id, "session id")
        require_text(self.owner_id, "owner id")

    def matches(self, request: Request) -> bool:
        return isinstance(request, Request) and (
            request.profile_id, request.session_id, request.owner_id
        ) == (self.profile_id, self.session_id, self.owner_id)


@dataclass(frozen=True, slots=True)
class LocalTextIngress:
    """Exact request captured from the local console before asking the model."""

    request: Request = field(repr=False)

    def __post_init__(self):
        if (not isinstance(self.request, Request) or self.request.owner_id != "local"
                or self.request.source is not RequestSource.TEXT or self.request.text is None):
            raise ValueError("a local text request is required")


@dataclass(frozen=True, slots=True)
class TrustedLocalControl:
    """An independently typed command from the trusted input adapter, never the model."""

    request: Request = field(repr=False)
    action: ActionProposal = field(repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.request, Request) or not isinstance(self.action, ActionProposal):
            raise ValueError("trusted local control requires a request and action")


@dataclass(frozen=True, slots=True)
class Authorization:
    """Permission for one capability call inside one scope; still not an effect."""

    capability: Capability
    proposal: ActionProposal = field(repr=False)
    request: Request = field(repr=False)
    scope: TrustedScope = field(repr=False)
    risk: Risk


@dataclass(frozen=True, slots=True)
class PendingConfirmation:
    """High-risk work parks here until the user decides (05.3 owns the flow)."""

    capability: Capability
    proposal: ActionProposal = field(repr=False)
    reason: str


@dataclass(frozen=True, slots=True)
class Refused:
    reason: Refusal
    detail: str
    proposal: ActionProposal | None = field(default=None, repr=False)


type Verdict = Authorization | PendingConfirmation | Refused


def _risk_for(capability: Capability) -> Risk:
    if capability.effect_kind is EffectKind.READ_ONLY:
        return Risk.READ
    if capability.effect_kind is EffectKind.LOCAL_CHANGE:
        return Risk.LOCAL_CHANGE
    return Risk.EXTERNAL


def authorize(decision: BrainDecision | TrustedLocalControl, catalog, scope: TrustedScope, *,
              external_request: Request | None = None,
              external_action: ActionProposal | None = None,
              target_profile: str | None = None,
              local_text: LocalTextIngress | None = None) -> Verdict:
    """The single Core entry: structural scope + catalog + argument validation."""
    if not isinstance(decision, (BrainDecision, TrustedLocalControl)):
        raise ValueError("a decision or trusted control is required")
    typed = isinstance(decision, TrustedLocalControl)
    if not isinstance(scope, TrustedScope):
        raise ValueError("a trusted scope is required")
    request = decision.request
    if not scope.matches(request):
        return Refused(Refusal.SCOPE_MISMATCH, "İstek bu kullanıcı, profil ve oturuma ait değil.")
    if isinstance(decision, BrainDecision):
        if decision.kind is not DecisionKind.TASK:
            return Refused(Refusal.NOT_A_TASK, "Sohbet/açıklama kararı eylem değildir.")
        if decision.missing_fields:
            return Refused(Refusal.MISSING_DATA,
                           "Eksik alanlar: " + ", ".join(decision.missing_fields))
    proposal = decision.action
    if proposal is None:
        return Refused(Refusal.MISSING_ACTION, "Bu görev için dar tipli eylem önerisi yok.")
    try:
        capability = catalog.hub.validate(proposal)
    except ValueError as error:
        reason = {"unknown capability": Refusal.UNKNOWN_CAPABILITY,
                  "unsupported capability": Refusal.UNSUPPORTED_CAPABILITY}.get(
                      str(error), Refusal.INVALID_ARGUMENTS)
        return Refused(reason, "Argüman veya yetenek doğrulanmadı: " + str(error), proposal)
    if isinstance(decision, BrainDecision):
        if decision.expert_id is not None and decision.expert_id != capability.expert_id:
            return Refused(Refusal.OWNER_MISMATCH,
                           "Öneri, seçilen uzmanın alanına ait değil.", proposal)
        if decision.domain_id is not None and decision.domain_id != capability.domain_id:
            return Refused(Refusal.OWNER_MISMATCH,
                           "Öneri, seçilen alanın dışında.", proposal)
    if typed and (request.source not in (RequestSource.TEXT, RequestSource.UI)
                  or (request.ui is not None and request.ui.action_id != proposal.capability_id)):
        return Refused(Refusal.SCOPE_MISMATCH, "Kontrol bu kaynak ve işlemle eşleşmiyor.", proposal)
    values = {argument.name: argument.value for argument in proposal.arguments}
    for spec in capability.arguments:
        if not spec.requires_request_percent or spec.name not in values:
            continue
        value = values[spec.name]
        if request.ui is not None and typed:
            level = value if 0 <= value <= 100 else None
        else:
            level = (requested_percent(request.text)
                     if request.source is RequestSource.TEXT and request.text else None)
        if level is None or level != value:
            return Refused(Refusal.INVALID_ARGUMENTS,
                           "İstenen düzey doğrulanmış 0–100 tam yüzdesi değil.", proposal)
    risk = _risk_for(capability)
    external = risk is Risk.EXTERNAL
    direct = (
        capability.allow_direct_local_text and isinstance(decision, BrainDecision)
        and isinstance(local_text, LocalTextIngress) and local_text.request == request
        and decision.task_shape is TaskShape.DIRECT and decision.relation is GoalRelation.NEW
        and not request.context and not decision.references
    )
    if direct:
        spec = capability.arguments[0]
        expected = (("set", capability.local_level_subject, values.get(spec.name))
                    if spec.requires_request_percent else ("open", values.get(spec.name), None))
        read = decision.local_effect
        if read is None or (read.operation, read.target, read.value) != expected:
            return Refused(Refusal.UNVERIFIED_LOCAL_CONTROL,
                           "Asıl komut ile önerilen işlem uyuşmadı; ayar değişmedi.", proposal)
        if capability.local_level_labels and not binds_level_target(
                request.text, capability.capability_id, catalog.hub.capabilities):
            return Refused(Refusal.INVALID_ARGUMENTS,
                           "Düzeyin hangi aygıta ait olduğu doğrulanamadı.", proposal)
        for spec in capability.arguments:
            if spec.literal_ids and spec.literal_identity(request.text) != values.get(spec.name):
                return Refused(Refusal.INVALID_ARGUMENTS,
                               "İstekte tek bir eşleşen uygulama kimliği doğrulanmadı.", proposal)
    if (typed and external) or (capability.requires_trusted_control and not (typed or direct)):
        return Refused(Refusal.UNVERIFIED_LOCAL_CONTROL,
                       "Cihaz işlemi için kullanıcıdan doğrudan doğrulanmış komut gerekir.", proposal)
    explicit = external_request is not None or external_action is not None
    if explicit and not (
            external and external_request == request and isinstance(external_action, ActionProposal)
            and external_action.capability_id == proposal.capability_id
            and external_action.matches_arguments(proposal.arguments)):
        return Refused(Refusal.SCOPE_MISMATCH, "Talimat bu istek ve hedefle eşleşmiyor.", proposal)
    payloads = [] if request.text is None else [Payload(DataSource.USER, request.text)]
    payloads.extend(Payload(DataSource.USER, arg.value)
                    for arg in proposal.arguments if type(arg.value) is str)
    policy = evaluate(payloads, scope_profile=scope.profile_id, target_profile=target_profile,
                      external_recipient=external, explicit_user_instruction=explicit)
    if not policy.allowed:
        if policy.asks_user:
            return PendingConfirmation(capability, proposal, policy.reason)
        return Refused(Refusal.DATA_POLICY, policy.reason, proposal)
    return Authorization(capability, proposal, decision.request, scope, risk)


def describe(verdict: Verdict) -> str:
    """One short Turkish sentence; it never claims an effect happened."""
    if isinstance(verdict, Authorization):
        return (f"Yetki verildi: {verdict.capability.capability_id} (risk={verdict.risk}). "
                "Henüz yürütülmedi.")
    if isinstance(verdict, PendingConfirmation):
        return ("Onay bekliyor: " + verdict.capability.capability_id + ". "
                + UNTRUSTED_PROPOSAL)
    return "Yürütülmedi: " + verdict.detail
