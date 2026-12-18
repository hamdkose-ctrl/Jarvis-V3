"""One Core authority: permission before execution, verified result acceptance after it.

Brain and expert output is a proposal, never permission. Core validation reads the
trusted Request, the same Catalog every other component reads, and the profile scope.
It never executes an effect; the domain owns the observation and Core accepts it.
"""

from dataclasses import asdict, dataclass, field
from hashlib import sha256
import json
from enum import StrEnum

from .capability import Capability, EffectKind
from .datapolicy import DataSource, Payload, evaluate
from .decision import ActionProposal, BrainDecision, DecisionKind, ExpertProposal, GoalRelation, TaskShape
from .level_evidence import clarified_percent, requested_percent
from .request import (ContextReference, Request, RequestSource, check_references, require_identifier,
                      require_references, require_text)
from .runtime import Correlation, EffectState, ResultStatus, WorkerResult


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
    INVALID_REFERENCE = "invalid_reference"
    UNVERIFIED_ACTION = "unverified_action"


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
    request_id: str | None = None
    available_references: tuple[ContextReference, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        require_text(self.profile_id, "profile id")
        require_text(self.session_id, "session id")
        require_text(self.owner_id, "owner id")
        require_references(self.available_references)
        if self.request_id is not None:
            require_identifier(self.request_id, "scope request id")
        elif self.available_references:
            raise ValueError("references require a scoped request")

    def matches(self, request: Request) -> bool:
        """Compare the trusted profile, owner, session and scoped request."""
        return (isinstance(request, Request)
                and (request.profile_id, request.session_id, request.owner_id)
                == (self.profile_id, self.session_id, self.owner_id)
                and (self.request_id is None or self.request_id == request.request_id))


@dataclass(frozen=True, slots=True)
class Instruction:
    """Trusted typed action or local ingress; neither is decoded from model output."""

    request: Request = field(repr=False)
    action: ActionProposal | None = field(default=None, repr=False)
    missing: tuple[str, ...] = ()
    argument_payloads: tuple[tuple[str, Payload], ...] = field(default=(), repr=False)
    local_direct: bool = False
    clarification_origin: Request | None = field(default=None, repr=False)
    clarification_answers: tuple[Request, ...] = field(default=(), repr=False)

    def __post_init__(self):
        if not isinstance(self.request, Request) or (
                self.action is not None and not isinstance(self.action, ActionProposal)):
            raise ValueError("invalid instruction")
        if type(self.missing) is not tuple:
            raise ValueError("invalid instruction gaps")
        if type(self.local_direct) is not bool or (self.local_direct and (
                self.request.source is not RequestSource.TEXT or self.request.owner_id != "local"
                or self.action is not None or self.missing or self.argument_payloads)):
            raise ValueError("invalid direct local input attestation")
        prior = self.clarification_origin
        if (type(self.clarification_answers) is not tuple
                or (self.clarification_answers and prior is None)):
            raise ValueError("invalid clarification input evidence")
        evidence = () if prior is None else (prior, *self.clarification_answers)
        seen_requests = {self.request.request_id}
        previous = None
        for item in evidence:
            if (not self.local_direct or not isinstance(item, Request)
                    or item.source is not RequestSource.TEXT or item.text is None or item.context
                    or (item.owner_id, item.profile_id) != (self.request.owner_id, self.request.profile_id)
                    or item.request_id in seen_requests or item.created_at >= self.request.created_at
                    or (previous is not None and item.created_at <= previous)):
                raise ValueError("invalid clarification input evidence")
            seen_requests.add(item.request_id)
            previous = item.created_at
        for name in self.missing:
            require_text(name, "instruction gap")
        if len(set(self.missing)) != len(self.missing):
            raise ValueError("duplicate instruction gaps")
        if self.action is not None and self.missing:
            raise ValueError("incomplete instruction cannot bind an action")
        if type(self.argument_payloads) is not tuple:
            raise ValueError("invalid argument provenance")
        text_args = {} if self.action is None else {
            arg.name: arg.value for arg in self.action.arguments if type(arg.value) is str}
        seen = set()
        for item in self.argument_payloads:
            if type(item) is not tuple or len(item) != 2:
                raise ValueError("invalid argument provenance")
            name, payload = item
            if (type(name) is not str or name in seen or name not in text_args
                    or not isinstance(payload, Payload) or payload.text != text_args[name]):
                raise ValueError("provenance must match the exact bound argument")
            seen.add(name)


@dataclass(frozen=True, slots=True)
class Authorization:
    """Permission for one capability call inside one scope; still not an effect."""

    capability: Capability
    proposal: ActionProposal = field(repr=False)
    request: Request = field(repr=False)
    scope: TrustedScope = field(repr=False)
    risk: Risk
    argument_payloads: tuple[tuple[str, Payload], ...] = field(default=(), repr=False)
    correlation: Correlation | None = field(default=None, repr=False)
    goal_reference: ContextReference | None = field(default=None, repr=False)
    clarification_origin_id: str | None = field(default=None, repr=False)
    clarification_answer_ids: tuple[str, ...] = field(default=(), repr=False)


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


def effect_target(action: ActionProposal, target: str) -> ContextReference:
    """Bind the exact typed arguments to an observed endpoint without storing its raw name."""
    require_text(target, "physical target")
    raw = json.dumps([asdict(action), target], sort_keys=True, allow_nan=False, separators=(",", ":"))
    return ContextReference("effect_target", sha256(raw.encode("utf-8")).hexdigest())


@dataclass(frozen=True, slots=True)
class ArtifactEvidence:
    """Domain-verified output identity and provenance, not permission to open it."""

    reference: ContextReference
    owner_id: str
    profile_id: str
    request_id: str
    source: str = field(repr=False)
    version: str

    def __post_init__(self):
        if not isinstance(self.reference, ContextReference):
            raise ValueError("artifact reference required")
        for value, name in ((self.owner_id, "owner"), (self.profile_id, "profile"),
                            (self.source, "source"), (self.version, "version")):
            require_text(value, name)
        require_identifier(self.request_id, "request id")

    def matches(self, authorization, observed):
        request = authorization.request
        return (self.reference == observed and
                (self.owner_id, self.profile_id, self.request_id) ==
                (request.owner_id, request.profile_id, request.request_id))


@dataclass(frozen=True, slots=True)
class Receipt:
    """Core-accepted observation; the canonical result is not copied."""

    authorization: Authorization = field(repr=False)
    result: WorkerResult = field(repr=False)
    artifact: ArtifactEvidence | None = field(default=None, repr=False)

    @property
    def observed(self):
        return self.result.value


@dataclass(frozen=True, slots=True)
class Mismatch:
    reason: str
    result: WorkerResult | None = field(default=None, repr=False)


def accept_result(authorization: Authorization, expected: Correlation, result: object,
                  *, verify) -> Receipt | Mismatch:
    """Accept only the authorized attempt and a domain-verified observation."""
    if not isinstance(authorization, Authorization) or not isinstance(expected, Correlation):
        return Mismatch("Yetkili yürütme kimliği yok.")
    request = authorization.request
    if (expected.request_id, expected.session_id, expected.owner_id, expected.profile_id) != (
            request.request_id, request.session_id, request.owner_id, request.profile_id
    ) or expected.attempt_id is None:
        return Mismatch("Yürütme kimliği yetkiyle eşleşmiyor.")
    if authorization.correlation is not None and authorization.correlation != expected:
        return Mismatch("Plan yürütme kimliği yetkiyle eşleşmiyor.")
    if not isinstance(result, WorkerResult):
        return Mismatch("Worker sonucu tipli değil.")
    if not result.matches_execution(expected, authorization.proposal):
        return Mismatch("Sonuç bu yetkili deneme ve argümanlara ait değil.", result)
    if result.status is ResultStatus.UNKNOWN:
        return Mismatch("Tamamlanma kanıtlanmadı; etki belirsiz.", result)
    if result.status is ResultStatus.FAILED and result.effect is EffectState.NONE:
        return Mismatch("Tamamlanma kanıtlanmadı; işlem uygulanmadı.", result)
    if result.status is not ResultStatus.SUCCEEDED:
        return Mismatch("Tamamlanma kanıtlanmadı.", result)
    if not result.matches_value_kind(authorization.capability.result_kind):
        return Mismatch("Gözlenen değer katalogdaki sonuç türüne uymuyor; tamamlanma kanıtlanmadı.", result)
    required_effect = (EffectState.NONE if authorization.capability.effect_kind is EffectKind.READ_ONLY
                       else EffectState.CONFIRMED)
    if result.effect is not required_effect or not result.evidence or not callable(verify):
        return Mismatch("Etki veya kanıt doğrulanmadı.", result)
    try:
        verified = verify(authorization, result)
    except Exception:
        return Mismatch("Alan gözlemi doğrulanamadı.", result)
    if isinstance(result.value, ContextReference):
        if (not isinstance(verified, ArtifactEvidence)
                or not verified.matches(authorization, result.value)
                or result.value.kind in ("goal", "goal_question")):
            return Mismatch("Çıktı kimliği veya kapsamı doğrulanamadı.", result)
        return Receipt(authorization, result, verified)
    if verified is not True:
        return Mismatch("Alan gözlemi doğrulanamadı.", result)
    return Receipt(authorization, result)


def _risk_for(capability: Capability) -> Risk:
    if capability.effect_kind is EffectKind.READ_ONLY:
        return Risk.READ
    if capability.effect_kind is EffectKind.LOCAL_CHANGE:
        return Risk.LOCAL_CHANGE
    return Risk.EXTERNAL


def authorize(decision: BrainDecision | ExpertProposal | Instruction, catalog, scope: TrustedScope, *,
              instruction: Instruction | None = None,
              target_profile: str | None = None) -> Verdict:
    """The only permission decision: exact request, reference, action and provenance."""
    if not isinstance(decision, (BrainDecision, ExpertProposal, Instruction)):
        raise ValueError("a proposal or typed instruction is required")
    typed = isinstance(decision, Instruction)
    if typed:
        if instruction is not None:
            return Refused(Refusal.SCOPE_MISMATCH, "Birden fazla talimat verildi.")
        instruction = decision
        request = instruction.request
        if request.source not in (RequestSource.UI, RequestSource.TEXT) or (
            request.ui is not None and (instruction.action is None
                                        or request.ui.action_id != instruction.action.capability_id)
        ):
            return Refused(Refusal.SCOPE_MISMATCH, "Kontrol bu kaynak ve işlemle eşleşmiyor.")
    if not isinstance(scope, TrustedScope):
        raise ValueError("a trusted scope is required")
    request = decision.request
    if not scope.matches(request):
        return Refused(Refusal.SCOPE_MISMATCH, "İstek bu kullanıcı, profil ve oturuma ait değil.")
    if instruction is not None and (
            not isinstance(instruction, Instruction) or instruction.request != request):
        return Refused(Refusal.SCOPE_MISMATCH, "Talimat bu isteğe ait değil.")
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
    if not typed and decision.expert_id is not None and decision.expert_id != capability.expert_id:
        return Refused(Refusal.OWNER_MISMATCH,
                       "Öneri, seçilen uzmanın alanına ait değil.", proposal)
    if (isinstance(decision, BrainDecision) and decision.domain_id is not None
            and decision.domain_id != capability.domain_id):
        return Refused(Refusal.OWNER_MISMATCH,
                       "Öneri, seçilen alanın dışında.", proposal)
    if request.source is RequestSource.VOICE and capability.effect_kind is not EffectKind.READ_ONLY:
        return Refused(Refusal.UNVERIFIED_ACTION, "Bu işlem için yazılı giriş kullan.", proposal)
    if typed and capability.effect_kind is EffectKind.EXTERNAL_CHANGE:
        return Refused(Refusal.UNVERIFIED_ACTION, "Yerel kontrol harici bir eylem başlatamaz.", proposal)
    goal_refs = tuple(ref for ref in decision.references if ref.kind == "goal") if isinstance(decision, BrainDecision) else ()
    continuation = (isinstance(decision, BrainDecision)
                    and decision.relation in (GoalRelation.CONTINUE, GoalRelation.CHANGE)
                    and decision.task_shape is TaskShape.DIRECT
                    and len(goal_refs) == 1 and goal_refs[0] in scope.available_references
                    and scope.request_id == request.request_id)
    if goal_refs and not continuation:
        return Refused(Refusal.INVALID_REFERENCE, "Doğrudan görev devamı tek güncel hedefe bağlı olmalı.", proposal)
    prior = None if instruction is None else instruction.clarification_origin
    if prior is not None and not continuation:
        return Refused(Refusal.SCOPE_MISMATCH, "Netleştirme girdisi bu hedefe bağlı değil.", proposal)
    values = {argument.name: argument.value for argument in proposal.arguments}
    for spec in capability.arguments:
        if spec.requires_request_percent and spec.name in values:
            value = values[spec.name]
            device = capability.capability_id if not typed and capability.local_level_labels else None
            if typed and request.ui is not None:
                level = value
            elif request.text is not None:
                level = requested_percent(request.text, for_device=device,
                                          capabilities=catalog.hub.capabilities)
                if level is None and prior is not None and device is not None:
                    level = clarified_percent(request.text, prior.text, for_device=device,
                                               capabilities=catalog.hub.capabilities,
                                               answers=tuple(item.text for item in instruction.clarification_answers))
            else:
                level = None
            if level is None or not 0 <= level <= 100 or level != value:
                detail = "İstenen yüzde veya aygıt doğrulanmadı." if device else "İstenen yüzde doğrulanmadı."
                return Refused(Refusal.INVALID_ARGUMENTS, detail, proposal)
        if not typed and spec.literal_ids and (
                request.text is None or spec.literal_identity(request.text) != values.get(spec.name)):
            return Refused(Refusal.INVALID_ARGUMENTS, "Uygulama kimliği doğrulanmadı.", proposal)
    references = (() if typed else
                  decision.references if isinstance(decision, BrainDecision) else decision.evidence)
    references += request.context + tuple(arg.value for arg in proposal.arguments
                                          if isinstance(arg.value, ContextReference))
    try:
        if references and scope.request_id != request.request_id:
            raise ValueError("unbound reference")
        check_references(references, scope.available_references)
    except ValueError:
        return Refused(Refusal.INVALID_REFERENCE, "Referans bu istekte güvenilir biçimde gözlenmedi.", proposal)
    bound = instruction is not None and instruction.action is not None
    if bound and (instruction.action.capability_id != proposal.capability_id
                  or not instruction.action.matches_arguments(proposal.arguments)):
        return Refused(Refusal.SCOPE_MISMATCH, "Talimat bu işlem ve hedefle eşleşmiyor.", proposal)
    if instruction is not None and instruction.missing:
        return Refused(Refusal.MISSING_DATA, "Yalnızca şu eksik bilgi sorulur: "
                       + ", ".join(instruction.missing), proposal)
    risk = _risk_for(capability)
    external = risk is Risk.EXTERNAL
    # Brain is the only semantic interpreter. This exception binds a proposal to an
    # actual local user's request and checked data, not an independent reading of intent.
    direct = (
        risk is Risk.LOCAL_CHANGE and capability.domain_id == "pc"
        and capability.allow_direct_local_text and isinstance(decision, BrainDecision)
        and instruction is not None and instruction.local_direct
        and scope.request_id == request.request_id
        and decision.task_shape is TaskShape.DIRECT
        and ((decision.relation is GoalRelation.NEW and not references)
             or (continuation and set(references) == set(goal_refs)))
    )
    if direct:
        spec = capability.arguments[0]
        expected = (("set", capability.local_level_subject, values[spec.name])
                    if spec.requires_request_percent else ("open", values[spec.name], None))
        effect = decision.local_effect
        if effect is None or (effect.operation, effect.target, effect.value) != expected:
            return Refused(Refusal.UNVERIFIED_ACTION, "Modelin işlem ve hedef bilgisi uyuşmadı.", proposal)
    known_sources = dict(instruction.argument_payloads) if bound else {}
    arguments = tuple((arg.name, known_sources.get(arg.name, Payload(DataSource.MODEL, arg.value)))
                      for arg in proposal.arguments if type(arg.value) is str)
    payloads = [] if request.text is None else [Payload(DataSource.USER, request.text)]
    payloads.extend(payload for _, payload in arguments)
    policy = evaluate(payloads, scope_profile=scope.profile_id, target_profile=target_profile,
                      external_recipient=external, explicit_user_instruction=bound)
    if not policy.allowed:
        if policy.asks_user:
            return PendingConfirmation(capability, proposal, policy.reason)
        return Refused(Refusal.DATA_POLICY, policy.reason, proposal)
    if not (bound or direct):
        return Refused(Refusal.UNVERIFIED_ACTION, "İşlem ve hedef güvenilir alan girdisiyle doğrulanmadı.", proposal)
    return Authorization(capability, proposal, request, scope, risk, arguments,
                         goal_reference=goal_refs[0] if continuation else None,
                         clarification_origin_id=prior.request_id if prior is not None else None,
                         clarification_answer_ids=(() if prior is None else
                             tuple(item.request_id for item in instruction.clarification_answers)))


def describe(verdict: Verdict) -> str:
    """One short Turkish sentence; it never claims an effect happened."""
    if isinstance(verdict, Authorization):
        return (f"Yetki verildi: {verdict.capability.capability_id} (risk={verdict.risk}). "
                "Henüz yürütülmedi.")
    if isinstance(verdict, PendingConfirmation):
        return ("Onay bekliyor: " + verdict.capability.capability_id + ". "
                + UNTRUSTED_PROPOSAL)
    return "Yürütülmedi: " + verdict.detail
