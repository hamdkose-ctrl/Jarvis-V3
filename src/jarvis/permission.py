"""05.2 - an explicit instruction is the permission; only a real gap asks.

The same Core entry decides. There is no second gate list and no extra
confirmation for an explicit, addressed, single-scope instruction.
"""

from dataclasses import dataclass, field, replace

from .core import PendingConfirmation, Refusal, Refused, TrustedScope, Verdict, authorize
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


def apply(decision: BrainDecision, catalog, scope: TrustedScope, *,
          instruction: Instruction | None = None, allow_external: bool = False) -> Verdict:
    """Core verdict, extended with the one honest question a gap deserves."""
    instruction = from_request(decision) if instruction is None else instruction
    if not isinstance(instruction, Instruction):
        raise ValueError("a trusted instruction is required")
    explicit_send = (not allow_external and _is_send_like(decision)
                     and instruction.explicit_recipient and instruction.explicit_channel
                     and instruction.explicit_content)
    if explicit_send:
        # The instruction itself is the permission for this one explicit send.
        allow_external = True
    verdict = authorize(decision, catalog, scope, allow_external=allow_external)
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
    return verdict


def needs_confirmation(verdict: Verdict) -> bool:
    return isinstance(verdict, PendingConfirmation)


def is_explicit_single_scope(decision: BrainDecision, instruction: Instruction) -> bool:
    """Never reopen a question the user already answered in this sentence."""
    return (decision.kind is DecisionKind.TASK
            and not decision.missing_fields
            and bool(instruction.text.strip()))
