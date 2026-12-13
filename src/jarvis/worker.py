"""05.4 - typed Worker call with real result acceptance.

Core authorizes; a registered Worker executes at most one typed step. A result is
accepted only when it reports the same capability, the same request, the same
arguments and an observable value. Anything else is a mismatch, never a success.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol, runtime_checkable

from .core import Authorization, TrustedScope
from .decision import Argument
from .request import require_text


class Outcome(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    NOT_AUTHORIZED = "not_authorized"


@dataclass(frozen=True, slots=True)
class WorkerResult:
    """What a Worker claims it did, with the observation that proves it."""

    capability_id: str
    request_id: str
    arguments: tuple[Argument, ...] = field(default=(), repr=False)
    observed: object = field(default=None, repr=False)
    detail: str = ""

    def __post_init__(self) -> None:
        require_text(self.capability_id, "capability id")
        require_text(self.request_id, "request id")
        if type(self.arguments) is not tuple or not all(
                isinstance(item, Argument) for item in self.arguments):
            raise ValueError("invalid result arguments")
        if type(self.detail) is not str:
            raise ValueError("invalid result detail")


@runtime_checkable
class Worker(Protocol):
    async def run(self, authorization: Authorization) -> WorkerResult:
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
class Receipt:
    """Accepted proof of one effect: capability, request, arguments and observation."""

    authorization: Authorization = field(repr=False)
    observed: object = field(repr=False)


@dataclass(frozen=True, slots=True)
class Mismatch:
    reason: str
    result: WorkerResult | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class NotAuthorized:
    detail: str


type Step = Receipt | Mismatch | NotAuthorized


async def execute(verdict: object, workers, scope: TrustedScope, *, revalidate_plan=None) -> Step:
    """One typed call. Core's verdict is required; nothing else is permission."""
    if not isinstance(verdict, Authorization):
        return NotAuthorized("Core yetki vermedi; hiçbir Worker çağrılmadı.")
    if not isinstance(scope, TrustedScope) or verdict.scope != scope:
        return NotAuthorized("Kapsam Core kararıyla aynı değil.")
    capability_id = verdict.capability.capability_id
    worker = workers.get(capability_id) if hasattr(workers, "get") else None
    if worker is None:
        return NotAuthorized("Bu yetenek için kayıtlı Worker yok.")
    if verdict.correlation is not None and (
            not callable(revalidate_plan) or revalidate_plan(verdict) is not True):
        return NotAuthorized("Plan artık geçerli değil; hiçbir Worker çağrılmadı.")
    result = await worker.run(verdict)
    if not isinstance(result, WorkerResult):
        return Mismatch("Worker sonucu tipli değil.")
    if result.capability_id != capability_id:
        return Mismatch("Worker farklı bir yetenek bildirdi.", result)
    if result.request_id != verdict.request.request_id:
        return Mismatch("Sonuç bu isteğe ait değil.", result)
    if not verdict.proposal.matches_arguments(result.arguments):
        return Mismatch("Sonuç farklı argümanlarla yapıldı.", result)
    if result.observed is None:
        return Mismatch("Gözlenen değer yok; etki kanıtlanmadı.", result)
    if not verdict.capability.result_kind.accepts(result.observed):
        return Mismatch("Gözlenen değer katalogdaki sonuç türüne uymuyor.", result)
    return Receipt(verdict, result.observed)


def describe(step: Step) -> str:
    """Short Turkish summary; only an accepted step may say it happened."""
    if isinstance(step, Receipt):
        return ("Yapıldı: " + step.authorization.capability.capability_id
                + "; gözlenen=" + str(step.observed))
    if isinstance(step, Mismatch):
        return "Sonuç kabul edilmedi: " + step.reason
    return "Yürütülmedi: " + step.detail
