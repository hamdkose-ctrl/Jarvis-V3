"""Shared runtime data. No task store, execution, or completion authority."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from math import isfinite

from .capability import ValueKind
from .decision import ActionProposal, Argument, ContractValue, require_value
from .request import (
    ContextReference, Request, RequestSource, require_identifier,
    require_references, require_text, require_utc,
)


class GoalLifecycle(StrEnum):
    CREATED = "created"
    RUNNING = "running"
    WAITING = "waiting"
    PAUSED = "paused"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class GoalIdentity:
    goal_id: str
    owner_id: str
    profile_id: str

    def __post_init__(self) -> None:
        require_identifier(self.goal_id, "goal id")
        require_text(self.owner_id, "owner id")
        require_text(self.profile_id, "profile id")


@dataclass(frozen=True, slots=True)
class Correlation:
    """Shape of the identity carried through a call, not proof of ownership."""

    session_id: str
    request_id: str | None = None
    owner_id: str | None = field(default=None, repr=False)
    profile_id: str | None = field(default=None, repr=False)
    goal: GoalIdentity | None = field(default=None, repr=False)
    plan_version: int | None = None
    step_id: str | None = None
    attempt_id: str | None = None

    @classmethod
    def from_request(cls, request: Request, **work):
        if not isinstance(request, Request):
            raise ValueError("invalid request")
        return cls(request.session_id, request.request_id, request.owner_id,
                   request.profile_id, **work)

    def __post_init__(self) -> None:
        require_identifier(self.session_id, "session id")
        if self.request_id is None:
            if any(value is not None for value in (
                    self.owner_id, self.profile_id, self.goal, self.plan_version,
                    self.step_id, self.attempt_id)):
                raise ValueError("work correlation requires a request")
        else:
            require_identifier(self.request_id, "request id")
            require_text(self.owner_id, "owner id")
            require_text(self.profile_id, "profile id")
        if self.goal is None:
            if self.plan_version is not None or self.step_id is not None:
                raise ValueError("plan and step require a goal")
        else:
            if not isinstance(self.goal, GoalIdentity) or (
                    self.goal.owner_id, self.goal.profile_id) != (
                        self.owner_id, self.profile_id):
                raise ValueError("goal ownership mismatch")
            if type(self.plan_version) is not int or self.plan_version < 1:
                raise ValueError("invalid plan version")
        if self.step_id is not None:
            require_identifier(self.step_id, "step id")
        if self.attempt_id is not None:
            require_identifier(self.attempt_id, "attempt id")


def require_code(value: str) -> None:
    require_text(value, "diagnostic code")
    if not value.isascii() or not all(
            char in "abcdefghijklmnopqrstuvwxyz0123456789_.-" for char in value):
        raise ValueError("invalid diagnostic code")


@dataclass(frozen=True, slots=True)
class RuntimeProblem:
    """Machine-readable diagnostic code. Do not put exception text here."""

    code: str

    def __post_init__(self) -> None:
        require_code(self.code)


class ResultStatus(StrEnum):
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    WAITING = "waiting"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


class EffectState(StrEnum):
    NONE = "none"
    CONFIRMED = "confirmed"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class WorkerResult:
    """Worker's candidate result; Core still verifies identity, evidence and effect."""

    correlation: Correlation
    capability_id: str
    status: ResultStatus
    effect: EffectState
    value: ContractValue = field(default=None, repr=False)
    evidence: tuple[ContextReference, ...] = field(default=(), repr=False)
    problem: RuntimeProblem | None = None
    arguments: tuple[Argument, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        if (not isinstance(self.correlation, Correlation)
                or self.correlation.attempt_id is None
                or (self.correlation.goal is not None and self.correlation.step_id is None)):
            raise ValueError("result requires an execution attempt")
        ActionProposal(self.capability_id, self.arguments)
        if not isinstance(self.status, ResultStatus) or not isinstance(self.effect, EffectState):
            raise ValueError("invalid result status")
        require_value(self.value)
        require_references(self.evidence)
        if self.problem is not None and not isinstance(self.problem, RuntimeProblem):
            raise ValueError("invalid result problem")
        if self.status is ResultStatus.SUCCEEDED:
            if not self.evidence or self.problem is not None:
                raise ValueError("success requires evidence and no problem")
        elif self.problem is None:
            raise ValueError("non-success requires a problem")
        if self.status is ResultStatus.PARTIAL and not self.evidence:
            raise ValueError("partial result requires evidence")
        if self.status not in (ResultStatus.SUCCEEDED, ResultStatus.PARTIAL) and self.value is not None:
            raise ValueError("non-result status cannot carry a result value")
        if (self.status is ResultStatus.UNKNOWN) != (self.effect is EffectState.UNKNOWN):
            raise ValueError("unknown effect requires unknown status")
        if self.effect is EffectState.CONFIRMED and self.status not in (
                ResultStatus.SUCCEEDED, ResultStatus.PARTIAL):
            raise ValueError("confirmed effect requires evidence-bearing result")

    def matches_execution(self, expected: Correlation, proposal: ActionProposal) -> bool:
        """Shape and exact attempt/arguments only, never evidence acceptance."""
        return (isinstance(expected, Correlation) and isinstance(proposal, ActionProposal)
                and self.correlation == expected and self.capability_id == proposal.capability_id
                and proposal.matches_arguments(self.arguments))

    def matches_value_kind(self, kind: ValueKind) -> bool:
        """Shape only; actual declared kind comes from the catalog, not the Worker."""
        return (self.status in (ResultStatus.SUCCEEDED, ResultStatus.PARTIAL)
                and isinstance(kind, ValueKind) and kind.accepts(self.value))


@dataclass(frozen=True, slots=True)
class Progress:
    completed: int
    total: int | None = None

    def __post_init__(self) -> None:
        if type(self.completed) is not int or self.completed < 0:
            raise ValueError("invalid completed work")
        if self.total is not None and (
                type(self.total) is not int or self.total < self.completed):
            raise ValueError("invalid total work")


class EventStatus(StrEnum):
    OK = "ok"
    NOT_PROCESSED = "not_processed"
    ERROR = "error"
    CANCELLED = "cancelled"
    PROGRESS = "progress"
    WAITING = "waiting"


@dataclass(frozen=True, slots=True)
class ModelUsage:
    """Provider-reported counters only; unknown is None, never inferred quota."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    reasoning_tokens: int | None = None

    def __post_init__(self):
        for value in (self.input_tokens, self.output_tokens, self.total_tokens, self.reasoning_tokens):
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError("invalid token count")

    @classmethod
    def reported(cls, *, input_tokens=None, output_tokens=None, total_tokens=None, reasoning_tokens=None):
        def count(value):
            return value if type(value) is int and value >= 0 else None
        return cls(*(count(value) for value in (input_tokens, output_tokens, total_tokens, reasoning_tokens)))

    def fields(self) -> dict:
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "total_tokens": self.total_tokens, "reasoning_tokens": self.reasoning_tokens}


@dataclass(frozen=True, slots=True)
class ModelDiagnostic:
    """Catalog identity and measured usage; no prompt, reply, credentials or quota estimate."""

    provider_id: str
    model_id: str
    usage: ModelUsage | None = None
    retry_after_s: int | None = None

    def __post_init__(self):
        for value in (self.provider_id, self.model_id):
            require_text(value, "model diagnostic identity")
            if len(value) > 200 or not value.isascii() or not all(
                    ch.isalnum() or ch in "._-/:@" for ch in value):
                raise ValueError("invalid model diagnostic identity")
        if self.usage is not None and not isinstance(self.usage, ModelUsage):
            raise ValueError("invalid model usage")
        if self.retry_after_s is not None and (
                type(self.retry_after_s) is not int or self.retry_after_s < 0):
            raise ValueError("invalid model retry delay")

    def fields(self):
        return {"provider_id": self.provider_id, "model_id": self.model_id,
                "usage": None if self.usage is None else self.usage.fields(),
                "retry_after_s": self.retry_after_s}


@dataclass(frozen=True, slots=True)
class RuntimeEvent:
    correlation: Correlation
    component: str
    event: str
    timestamp: datetime
    duration_ms: int | float
    status: EventStatus
    source: RequestSource | None = None
    problem: RuntimeProblem | None = None
    progress: Progress | None = None
    model: ModelDiagnostic | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.correlation, Correlation):
            raise ValueError("invalid event correlation")
        require_code(self.component)
        require_code(self.event)
        require_utc(self.timestamp)
        if (type(self.duration_ms) not in (int, float) or self.duration_ms < 0
                or (type(self.duration_ms) is float and not isfinite(self.duration_ms))):
            raise ValueError("invalid event duration")
        if not isinstance(self.status, EventStatus):
            raise ValueError("invalid event status")
        if self.source is not None and (
                not isinstance(self.source, RequestSource) or self.correlation.request_id is None):
            raise ValueError("invalid event source")
        if self.problem is not None and not isinstance(self.problem, RuntimeProblem):
            raise ValueError("invalid event problem")
        if self.status is EventStatus.ERROR and self.problem is None:
            raise ValueError("error event requires a problem")
        if self.progress is not None and not isinstance(self.progress, Progress):
            raise ValueError("invalid event progress")
        if (self.status is EventStatus.PROGRESS) != (self.progress is not None):
            raise ValueError("progress event requires progress data")
        if self.model is not None:
            if (not isinstance(self.model, ModelDiagnostic) or self.component != "provider"
                    or self.correlation.request_id is None or self.event not in ("model.attempt", "model.blocked")
                    or (self.event == "model.attempt") != (self.correlation.attempt_id is not None)
                    or (self.status is EventStatus.OK) != (self.model.usage is not None)
                    or (self.model.retry_after_s is not None and self.status is not EventStatus.ERROR)):
                raise ValueError("invalid model event")

    def log_fields(self) -> dict:
        """Explicit diagnostic fields only; never serialize request/result content."""
        trace = self.correlation
        item = {
            "timestamp": self.timestamp.isoformat(),
            "component": self.component,
            "session_id": trace.session_id,
            "event": self.event,
            "status": self.status.value,
            "duration_ms": self.duration_ms,
        }
        if trace.request_id is not None:
            item["request_id"] = trace.request_id
        if self.source is not None:
            item["source"] = self.source.value
        if trace.goal is not None:
            item["goal_id"] = trace.goal.goal_id
            item["plan_version"] = trace.plan_version
        if trace.step_id is not None:
            item["step_id"] = trace.step_id
        if trace.attempt_id is not None:
            item["attempt_id"] = trace.attempt_id
        if self.problem is not None:
            item["error_code"] = self.problem.code
        if self.progress is not None:
            item["progress"] = {"completed": self.progress.completed, "total": self.progress.total}
        if self.model is not None:
            item["model"] = self.model.fields()
        return item
