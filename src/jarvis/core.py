"""One Core authority: it decides whether a proposal may act, and nothing else.

Brain and expert output is a proposal, never permission. Core validation reads the
trusted Request, the same Catalog every other component reads, and the profile scope.
It never executes an effect; 05.4 adds the typed Worker call behind this verdict.
"""

from dataclasses import dataclass, field
from enum import StrEnum

from .capability import Capability, EffectKind
from .decision import ActionProposal, BrainDecision, DecisionKind
from .level_evidence import requested_percent
from .request import Request, RequestSource, require_text


class Refusal(StrEnum):
    NOT_A_TASK = "not_a_task"
    MISSING_ACTION = "missing_action"
    MISSING_DATA = "missing_data"
    UNKNOWN_CAPABILITY = "unknown_capability"
    UNSUPPORTED_CAPABILITY = "unsupported_capability"
    OWNER_MISMATCH = "owner_mismatch"
    SCOPE_MISMATCH = "scope_mismatch"
    INVALID_ARGUMENTS = "invalid_arguments"
    UNVERIFIED_LOCAL_CONTROL = "unverified_local_control"
    EXTERNAL_NEEDS_CONFIRMATION = "external_needs_confirmation"
    DATA_POLICY = "data_policy"


UNTRUSTED_PROPOSAL = "Brain önerisi yetki değildir; hiçbir eylem yürütülmedi."

# A chat/explanation/audit answer may describe, but never report, completed work.
# Any effect claim belongs to a real Core receipt, which the CLI does not have yet.
_PAST_CLAIM = ("düşürdüm", "açtım", "kapattım", "sildim", "kıstım", "artırdım", "değiştirdim",
               "gönderdim", "yaptım", "ayarladım", "başlattım", "durdurdum", "kaydettim",
               "tamamlandı", "tamamladım", "yükledim", "indirdim", "oluşturdum", "taşıdım")


def is_unverified_claim(kind, reply: str | None) -> bool:
    """True only for a heard effect claim outside a task decision."""
    if reply is None or getattr(kind, "value", kind) == "task":
        return False
    flat = " ".join(reply.casefold().split())
    return any(claim in flat for claim in _PAST_CLAIM)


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


def authorize(decision: BrainDecision, catalog, scope: TrustedScope, *,
              allow_external: bool = False,
              trusted_control: TrustedLocalControl | None = None) -> Verdict:
    """The single Core entry: structural scope + catalog + argument validation."""
    if not isinstance(decision, BrainDecision):
        raise ValueError("a decision is required")
    if not isinstance(scope, TrustedScope):
        raise ValueError("a trusted scope is required")
    if type(allow_external) is not bool:
        raise ValueError("invalid external decision")
    if not scope.matches(decision.request):
        return Refused(Refusal.SCOPE_MISMATCH, "İstek bu kullanıcı, profil ve oturuma ait değil.")
    if decision.kind is not DecisionKind.TASK:
        return Refused(Refusal.NOT_A_TASK, "Sohbet/açıklama kararı eylem değildir.")
    if decision.missing_fields:
        return Refused(Refusal.MISSING_DATA,
                       "Eksik alanlar: " + ", ".join(decision.missing_fields))
    proposal = decision.action
    if proposal is None:
        return Refused(Refusal.MISSING_ACTION, "Bu görev için dar tipli eylem önerisi yok.")
    try:
        capability = catalog.hub.get(proposal.capability_id)
    except ValueError:
        return Refused(Refusal.UNKNOWN_CAPABILITY, "Bu yetenek katalogda yok.", proposal)
    if decision.expert_id is not None and decision.expert_id != capability.expert_id:
        return Refused(Refusal.OWNER_MISMATCH,
                       "Öneri, seçilen uzmanın alanına ait değil.", proposal)
    if decision.domain_id is not None and decision.domain_id != capability.domain_id:
        return Refused(Refusal.OWNER_MISMATCH,
                       "Öneri, seçilen alanın dışında.", proposal)
    try:
        catalog.hub.validate(proposal)
    except ValueError as error:
        reason = (Refusal.UNSUPPORTED_CAPABILITY if str(error) == "unsupported capability"
                  else Refusal.INVALID_ARGUMENTS)
        return Refused(reason, "Argüman veya yetenek doğrulanmadı: " + str(error), proposal)
    values = {argument.name: argument.value for argument in proposal.arguments}
    for spec in capability.arguments:
        if spec.requires_request_percent and spec.name in values:
            level = (requested_percent(decision.request.text)
                     if decision.request.source is RequestSource.TEXT and decision.request.text else None)
            if level is None or level != values[spec.name]:
                return Refused(Refusal.INVALID_ARGUMENTS,
                               "Önerilen seviye istekteki tek açık tam yüzdeyle eşleşmedi.", proposal)
    if capability.requires_trusted_control and (
            not isinstance(trusted_control, TrustedLocalControl)
            or trusted_control.request != decision.request
            or trusted_control.action.capability_id != proposal.capability_id
            or not trusted_control.action.matches_arguments(proposal.arguments)):
        return Refused(Refusal.UNVERIFIED_LOCAL_CONTROL,
                       "Cihaz işlemi için kullanıcıdan doğrudan doğrulanmış komut gerekir.", proposal)
    risk = _risk_for(capability)
    if risk is Risk.EXTERNAL and not allow_external:
        return PendingConfirmation(capability, proposal,
                                   "Dış etki için kullanıcı onayı gerekir.")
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
