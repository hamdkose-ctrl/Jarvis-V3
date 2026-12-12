"""05.2 - an explicit instruction is the permission; only a real gap asks.

The same Core entry decides. There is no second gate list and no extra
confirmation for an explicit, addressed, single-scope instruction.
"""

from dataclasses import dataclass, field, replace

from .core import PendingConfirmation, Refusal, Refused, TrustedLocalControl, TrustedScope, Verdict, authorize
from .capability import EffectKind
from .datapolicy import DataPolicy, DataSource, Payload, evaluate
from .decision import BrainDecision, DecisionKind


@dataclass(frozen=True, slots=True)
class Instruction:
    """What the trusted runtime saw: the user's own words, never model output."""

    text: str = field(repr=False)
    explicit_recipient: bool = False
    explicit_channel: bool = False
    explicit_content: bool = False

    def __post_init__(self) -> None:
        if type(self.text) is not str:
            raise ValueError("invalid instruction text")
        for value in (self.explicit_recipient, self.explicit_channel, self.explicit_content):
            if type(value) is not bool:
                raise ValueError("invalid instruction flags")


def from_request(decision: BrainDecision) -> Instruction:
    """The instruction is the request the decision is bound to; nothing else."""
    return Instruction(decision.request.text or "")


def _is_send_like(decision: BrainDecision) -> bool:
    intent = decision.intent.casefold()
    return any(word in intent for word in ("gönder", "send", "paylaş", "email", "mail"))


def _external_recipient(action, catalog) -> bool:
    """Content that leaves the user's world: a known external-effect card with a target."""
    if action is None or not action.arguments:
        return False
    try:
        capability = catalog.capability(action.capability_id)
    except (KeyError, ValueError):
        return False
    return capability.effect_kind is EffectKind.EXTERNAL_CHANGE


def apply(decision: BrainDecision, catalog, scope: TrustedScope, *,
          instruction: Instruction | None = None, allow_external: bool = False,
          target_profile: str | None = None,
          trusted_control: TrustedLocalControl | None = None) -> Verdict:
    """Core verdict, extended with the one honest data-policy answer."""
    instruction = from_request(decision) if instruction is None else instruction
    if not isinstance(instruction, Instruction):
        raise ValueError("a trusted instruction is required")
    external = _external_recipient(decision.action, catalog)
    explicit_send = (not allow_external and _is_send_like(decision) and external
                     and instruction.explicit_recipient and instruction.explicit_channel
                     and instruction.explicit_content)
    policy: DataPolicy = evaluate(
        (Payload(DataSource.USER, instruction.text),),
        scope_profile=scope.profile_id, target_profile=target_profile,
        external_recipient=external, explicit_user_instruction=explicit_send)
    if not policy.allowed and not policy.asks_user:
        # A secret or another profile's record is data that never leaves at all.
        return Refused(Refusal.DATA_POLICY, policy.reason, decision.action)
    if policy.allowed and explicit_send:
        # The instruction itself is the permission for this one explicit send.
        allow_external = True
    verdict = authorize(decision, catalog, scope, allow_external=allow_external,
                        trusted_control=trusted_control)
    if isinstance(verdict, PendingConfirmation) and _is_send_like(decision):
        missing = []
        if not instruction.explicit_recipient:
            missing.append("alıcı")
        if not instruction.explicit_channel:
            missing.append("kanal")
        if not instruction.explicit_content:
            missing.append("içerik")
        if missing:
            return Refused(Refusal.MISSING_DATA,
                           "Yalnızca şu eksik bilgi sorulur: " + ", ".join(missing),
                           decision.action)
        if not policy.allowed:
            # A real data exit without the user's explicit instruction: ask, never widen.
            return Refused(Refusal.EXTERNAL_NEEDS_CONFIRMATION, policy.reason, decision.action)
    return verdict


def needs_confirmation(verdict: Verdict) -> bool:
    return isinstance(verdict, PendingConfirmation)


def is_explicit_single_scope(decision: BrainDecision, instruction: Instruction) -> bool:
    """Never reopen a question the user already answered in this sentence."""
    return (decision.kind is DecisionKind.TASK
            and not decision.missing_fields
            and bool(instruction.text.strip()))
