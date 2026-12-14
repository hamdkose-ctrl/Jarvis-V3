"""05.4 - transport one authorized call; Core alone accepts its result."""

from dataclasses import dataclass
from typing import Protocol, runtime_checkable
from uuid import uuid4

from .core import Authorization, Mismatch, Receipt, TrustedScope, accept_result
from .runtime import Correlation, WorkerResult


@runtime_checkable
class Worker(Protocol):
    async def run(self, authorization: Authorization, *, correlation: Correlation) -> WorkerResult:
        """Perform exactly the authorized step; never widen the scope."""
        ...


@runtime_checkable
class ObservationVerifier(Protocol):
    """Optional developer-owned domain check for an existing read-only observation.

    Must inspect the same authorized source, return exact True only for still
    valid evidence and never modify the source or dispatch the planned action.
    """
    def verify_observation(self, authorization: Authorization, observed: object,
                           evidence: tuple) -> bool:
        ...


@dataclass(frozen=True, slots=True)
class NotAuthorized:
    detail: str


type Step = Receipt | Mismatch | NotAuthorized


async def execute(verdict: object, workers, scope: TrustedScope, *, verifiers=None, revalidate_plan=None) -> Step:
    """Dispatch only with a Core verdict and an existing domain verifier."""
    if not isinstance(verdict, Authorization):
        return NotAuthorized("Core yetki vermedi; hiçbir Worker çağrılmadı.")
    if not isinstance(scope, TrustedScope) or verdict.scope != scope or not scope.matches(verdict.request):
        return NotAuthorized("Kapsam Core kararıyla aynı değil.")
    capability_id = verdict.capability.capability_id
    if verdict.proposal.capability_id != capability_id:
        return NotAuthorized("Core karari ile teklif farkli yeteneklere ait.")
    worker = workers.get(capability_id) if hasattr(workers, "get") else None
    if worker is None:
        return NotAuthorized("Bu yetenek için kayıtlı Worker yok.")
    verify = verifiers.get(capability_id) if hasattr(verifiers, "get") else None
    if not callable(verify):
        return NotAuthorized("Bu yetenek için kayıtlı alan doğrulayıcısı yok.")
    correlation = verdict.correlation
    if correlation is not None:
        if not callable(revalidate_plan) or revalidate_plan(verdict) is not True:
            return NotAuthorized("Plan artık geçerli değil; hiçbir Worker çağrılmadı.")
    else:
        correlation = Correlation.from_request(verdict.request, attempt_id=uuid4().hex)
    try:
        result = await worker.run(verdict, correlation=correlation)
    except Exception:
        return Mismatch("Worker tamamlanması doğrulanamadı; etki bilinmiyor.")
    return accept_result(verdict, correlation, result, verify=verify)


def describe(step: Step) -> str:
    """Presentation only; an accepted receipt is the sole success path."""
    if isinstance(step, Receipt):
        return ("Yapıldı: " + step.authorization.capability.capability_id
                + "; gözlenen=" + str(step.observed))
    if isinstance(step, Mismatch):
        return "Sonuç kabul edilmedi: " + step.reason
    return "Yürütülmedi: " + step.detail
