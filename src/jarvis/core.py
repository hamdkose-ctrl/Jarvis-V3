"""One Core authority: it decides whether a proposal may act, and nothing else.

Brain and expert output is a proposal, never permission. Core validation reads the
trusted Request, the same Catalog every other component reads, and the profile scope.
It never executes an effect; 05.4 adds the typed Worker call behind this verdict.
"""

from dataclasses import dataclass, field
from enum import StrEnum

from .capability import Capability, EffectKind
from .datapolicy import DataSource, Payload, evaluate
from .decision import ActionProposal, BrainDecision, DecisionKind
from .request import Request, require_text
from .runtime import Correlation


class Refusal(StrEnum):
    NOT_A_TASK = "not_a_task"
    MISSING_ACTION = "missing_action"
    MISSING_DATA = "missing_data"
    UNKNOWN_CAPABILITY = "unknown_capability"
    UNSUPPORTED_CAPABILITY = "unsupported_capability"
    OWNER_MISMATCH = "owner_mismatch"
    INVALID_ARGUMENTS = "invalid_arguments"
    SCOPE_MISMATCH = "scope_mismatch"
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


@dataclass(frozen=True, slots=True)
class Authorization:
    """Permission for one capability call inside one scope; still not an effect."""

    capability: Capability
    proposal: ActionProposal = field(repr=False)
    request: Request = field(repr=False)
    scope: TrustedScope = field(repr=False)
    risk: Risk
    correlation: Correlation | None = field(default=None, repr=False)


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


def authorize(decision: BrainDecision, catalog, scope: TrustedScope, *,
              external_request: Request | None = None,
              external_action: ActionProposal | None = None,
              target_profile: str | None = None) -> Verdict:
    """The single Core entry: structural scope + catalog + argument validation."""
    if not isinstance(decision, BrainDecision):
        raise ValueError("a decision is required")
    if not isinstance(scope, TrustedScope):
        raise ValueError("a trusted scope is required")
    request = decision.request
    if (request.profile_id, request.session_id, request.owner_id) != (
            scope.profile_id, scope.session_id, scope.owner_id):
        return Refused(Refusal.SCOPE_MISMATCH, "İstek bu kullanıcı, profil ve oturuma ait değil.")
    if decision.kind is not DecisionKind.TASK:
        return Refused(Refusal.NOT_A_TASK, "Sohbet/açıklama kararı eylem değildir.")
    if decision.missing_fields:
        return Refused(Refusal.MISSING_DATA,
                       "Eksik alanlar: " + ", ".join(decision.missing_fields))
    proposal = decision.action
    if proposal is None:
        return Refused(Refusal.MISSING_ACTION, "Bu görev için dar tipli eylem önerisi yok.")
    return _authorize_action(request, proposal, catalog, scope,
                             expert_id=decision.expert_id, domain_id=decision.domain_id,
                             external_request=external_request, external_action=external_action,
                             target_profile=target_profile)


def _authorize_action(request: Request, proposal: ActionProposal, catalog, scope: TrustedScope, *,
                      expert_id=None, domain_id=None, external_request=None,
                      external_action=None, target_profile=None) -> Verdict:
    """Shared technical check for direct and already Core-bound plan actions."""
    if (request.profile_id, request.session_id, request.owner_id) != (
            scope.profile_id, scope.session_id, scope.owner_id):
        return Refused(Refusal.SCOPE_MISMATCH, "İstek bu kullanıcı, profil ve oturuma ait değil.")
    try:
        capability = catalog.hub.validate(proposal)
    except ValueError as error:
        reason = {"unknown capability": Refusal.UNKNOWN_CAPABILITY,
                  "unsupported capability": Refusal.UNSUPPORTED_CAPABILITY}.get(
                      str(error), Refusal.INVALID_ARGUMENTS)
        return Refused(reason, "Argüman veya yetenek doğrulanmadı: " + str(error), proposal)
    if expert_id is not None and expert_id != capability.expert_id:
        return Refused(Refusal.OWNER_MISMATCH,
                       "Öneri, seçilen uzmanın alanına ait değil.", proposal)
    if domain_id is not None and domain_id != capability.domain_id:
        return Refused(Refusal.OWNER_MISMATCH,
                       "Öneri, seçilen alanın dışında.", proposal)
    risk = _risk_for(capability)
    external = risk is Risk.EXTERNAL
    explicit = external_request is not None or external_action is not None
    if explicit and not (
            external and external_request == request and isinstance(external_action, ActionProposal)
            and external_action.capability_id == proposal.capability_id
            and external_action.matches_arguments(proposal.arguments)):
        return Refused(Refusal.SCOPE_MISMATCH, "Talimat bu istek ve hedefle eşleşmiyor.", proposal)
    payloads = [Payload(DataSource.USER, request.text)]
    payloads.extend(Payload(DataSource.USER, arg.value)
                    for arg in proposal.arguments if type(arg.value) is str)
    policy = evaluate(payloads, scope_profile=scope.profile_id, target_profile=target_profile,
                      external_recipient=external, explicit_user_instruction=explicit)
    if not policy.allowed:
        if policy.asks_user:
            return PendingConfirmation(capability, proposal, policy.reason)
        return Refused(Refusal.DATA_POLICY, policy.reason, proposal)
    return Authorization(capability, proposal, request, scope, risk)


def describe(verdict: Verdict) -> str:
    """One short Turkish sentence; it never claims an effect happened."""
    if isinstance(verdict, Authorization):
        return (f"Yetki verildi: {verdict.capability.capability_id} (risk={verdict.risk}). "
                "Henüz yürütülmedi.")
    if isinstance(verdict, PendingConfirmation):
        return ("Onay bekliyor: " + verdict.capability.capability_id + ". "
                + UNTRUSTED_PROPOSAL)
    return "Yürütülmedi: " + verdict.detail
