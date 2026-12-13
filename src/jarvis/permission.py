"""Bind trusted input to a single Core decision, independent of model wording."""

from dataclasses import dataclass, field

from .core import (LocalTextIngress, PendingConfirmation, Refusal, Refused, TrustedLocalControl, TrustedScope,
                   Verdict, authorize)
from .decision import ActionProposal, BrainDecision
from .request import Request


@dataclass(frozen=True, slots=True)
class Instruction:
    """The runtime supplies the requested action independently of the Brain proposal."""

    request: Request = field(repr=False)
    send: ActionProposal | None = field(default=None, repr=False)
    missing: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.request, Request) or (
                self.send is not None and not isinstance(self.send, ActionProposal)):
            raise ValueError("invalid instruction")
        if type(self.missing) is not tuple or not all(
                name in ("alıcı", "kanal", "içerik") for name in self.missing):
            raise ValueError("invalid instruction gaps")


def apply(decision: BrainDecision | TrustedLocalControl, catalog, scope: TrustedScope, *,
          instruction: Instruction | None = None,
          target_profile: str | None = None,
          local_text: LocalTextIngress | None = None) -> Verdict:
    if instruction is not None and (
            not isinstance(instruction, Instruction) or instruction.request != decision.request):
        return Refused(Refusal.SCOPE_MISMATCH, "Talimat bu isteğe ait değil.")
    missing = ("alıcı", "kanal", "içerik") if instruction is None else instruction.missing
    send = instruction.send if instruction is not None and not missing else None
    verdict = authorize(decision, catalog, scope, target_profile=target_profile,
                        external_request=instruction.request if send is not None else None,
                        external_action=send, local_text=local_text)
    if isinstance(verdict, PendingConfirmation) and missing:
        return Refused(Refusal.MISSING_DATA,
                       "Yalnızca şu eksik bilgi sorulur: " + ", ".join(missing), decision.action)
    return verdict
