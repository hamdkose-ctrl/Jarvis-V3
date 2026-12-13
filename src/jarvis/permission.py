"""Bind trusted ingress to the single Core permission decision."""

from .core import Instruction, PendingConfirmation, Refusal, Refused, TrustedScope, Verdict, authorize
from .decision import BrainDecision, ExpertProposal


def apply(decision: BrainDecision | ExpertProposal | Instruction, catalog, scope: TrustedScope, *,
          instruction: Instruction | None = None,
          target_profile: str | None = None) -> Verdict:
    # Without explicit runtime evidence the external flow names its known gaps.
    # Core alone decides whether the proposal is authorized.
    verdict = authorize(decision, catalog, scope, instruction=instruction,
                        target_profile=target_profile)
    if isinstance(verdict, PendingConfirmation) and instruction is None:
        return Refused(Refusal.MISSING_DATA,
                       "Yalnızca şu eksik bilgi sorulur: alıcı, kanal, içerik", verdict.proposal)
    return verdict
