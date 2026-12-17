"""Brain and expert proposals: immutable data, never an execution or permission."""

from dataclasses import dataclass, field
from enum import StrEnum
from math import isfinite

from .request import ContextReference, Request, require_references, require_text


class DecisionKind(StrEnum):
    CHAT = "chat"
    TASK = "task"
    EXPLANATION = "explanation"
    AUDIT = "audit"
    REPORT = "report"
    PROHIBITION = "prohibition"
    METHOD = "method"
    EXAMPLE = "example"
    CONDITIONAL_TASK = "conditional_task"

    @property
    def family(self):
        """Broad behavior group derived from the sole communication label."""
        if self in (DecisionKind.REPORT, DecisionKind.PROHIBITION):
            return DecisionKind.CHAT
        if self in (DecisionKind.METHOD, DecisionKind.EXAMPLE):
            return DecisionKind.EXPLANATION
        if self is DecisionKind.CONDITIONAL_TASK:
            return DecisionKind.TASK
        return self

    @property
    def is_task(self) -> bool:
        return self.family is DecisionKind.TASK


class GoalRelation(StrEnum):
    NEW = "new"
    CONTINUE = "continue"
    ADD = "add"
    CHANGE = "change"
    PAUSE = "pause"
    RESUME = "resume"
    CANCEL = "cancel"


class TaskShape(StrEnum):
    DIRECT = "direct"
    BATCH = "batch"
    LONG = "long"
    SCHEDULED = "scheduled"


REPLY_LIMIT = 4000


def require_missing_fields(fields: tuple[str, ...]) -> None:
    if type(fields) is not tuple:
        raise ValueError("invalid missing fields")
    for name in fields:
        require_text(name, "missing field")
    if len(set(fields)) != len(fields):
        raise ValueError("duplicate missing fields")

type ContractValue = str | int | float | bool | None | ContextReference


def require_value(value: ContractValue) -> None:
    if (type(value) not in (str, int, float, bool, type(None))
            and not isinstance(value, ContextReference)):
        raise ValueError("invalid contract value")
    if type(value) is float and not isfinite(value):
        raise ValueError("nonfinite contract value")


@dataclass(frozen=True, slots=True)
class Argument:
    """A proposed scalar value or reference, not a validated domain argument."""

    name: str
    value: ContractValue = field(repr=False)

    def __post_init__(self) -> None:
        require_text(self.name, "argument name")
        require_value(self.value)


@dataclass(frozen=True, slots=True)
class ActionProposal:
    """Shared Brain/expert proposal. Catalog and Core must validate it."""

    capability_id: str
    arguments: tuple[Argument, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        require_text(self.capability_id, "capability id")
        if type(self.arguments) is not tuple or not all(
                isinstance(item, Argument) for item in self.arguments):
            raise ValueError("invalid proposed arguments")
        names = tuple(item.name for item in self.arguments)
        if len(set(names)) != len(names):
            raise ValueError("duplicate argument names")

    def matches_arguments(self, reported: tuple[Argument, ...]) -> bool:
        return len(self.arguments) == len(reported) and all(
            type(expected.value) is type(actual.value) and expected == actual
            for expected, actual in zip(self.arguments, reported)
        )


@dataclass(frozen=True, slots=True)
class LocalEffect:
    """Effect read from the whole request before a tool is chosen. No authority."""

    target: str
    operation: str
    value: int | None = field(repr=False)

    def __post_init__(self) -> None:
        if self.operation == "set":
            if self.target not in ("screen", "audio") or type(self.value) is not int or not 0 <= self.value <= 100:
                raise ValueError("local_effect set requires screen/audio and integer value 0-100")
        elif self.operation == "open":
            if self.target not in ("chrome", "edge") or self.value is not None:
                raise ValueError("invalid read app effect")
        else:
            raise ValueError("unknown read operation")


@dataclass(frozen=True, slots=True)
class MemoryTarget:
    """One requested record label and its literal mention, not a value or permission."""

    label: str = field(repr=False)
    mention: str = field(repr=False)

    def __post_init__(self):
        require_text(self.label, "memory label")
        require_text(self.mention, "memory mention")
        if max(len(self.label), len(self.mention)) > 160:
            raise ValueError("memory target too long")


@dataclass(frozen=True, slots=True)
class BrainDecision:
    """Semantic proposal bound to the original Request, not a new user request."""

    request: Request = field(repr=False)
    kind: DecisionKind
    intent: str = field(repr=False)
    relation: GoalRelation | None = None
    domain_id: str | None = None
    expert_id: str | None = None
    task_shape: TaskShape | None = None
    references: tuple[ContextReference, ...] = field(default=(), repr=False)
    missing_fields: tuple[str, ...] = field(default=(), repr=False)
    action: ActionProposal | None = field(default=None, repr=False)
    # The one voice: chat/explanation/audit must answer; a task may add a short
    # acknowledgement. It is presentation bound to this decision, never an effect.
    reply: str | None = field(default=None, repr=False)
    local_effect: LocalEffect | None = field(default=None, repr=False)
    memory_question: bool = False
    recall_context: bool = False
    memory_target: MemoryTarget | None = field(default=None, repr=False)
    plan_seed: ActionProposal | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.request, Request) or self.request.text is None:
            raise ValueError("Brain decision requires a text request")
        if not isinstance(self.kind, DecisionKind):
            raise ValueError("invalid decision kind")
        require_text(self.intent, "intent")
        if type(self.memory_question) is not bool or (self.memory_question and (
                self.kind is not DecisionKind.CHAT or self.relation not in (None, GoalRelation.NEW)
                or self.task_shape is not None or self.domain_id is not None or self.expert_id is not None
                or self.references or self.action is not None or self.local_effect is not None)):
            raise ValueError("memory question requires plain chat without actions or references")
        if self.memory_target is not None and (
                not isinstance(self.memory_target, MemoryTarget) or not self.memory_question):
            raise ValueError("record target requires a memory question")
        if type(self.recall_context) is not bool or (self.recall_context and (
                self.kind not in (DecisionKind.CHAT, DecisionKind.EXPLANATION))):
            raise ValueError("recall_context must be boolean; true only for chat/explanation")
        if self.relation is not None and not isinstance(self.relation, GoalRelation):
            raise ValueError("invalid goal relation")
        if self.task_shape is not None and not isinstance(self.task_shape, TaskShape):
            raise ValueError("invalid task shape")
        for name, value in (("domain", self.domain_id), ("expert", self.expert_id)):
            if value is not None:
                require_text(value, name)
        if self.kind.is_task and not self.missing_fields and (
                self.relation is None or self.task_shape is None):
            raise ValueError("resolved task requires relation and shape")
        require_references(self.references)
        require_missing_fields(self.missing_fields)
        if self.reply is not None:
            require_text(self.reply, "reply")
            if len(self.reply) > REPLY_LIMIT:
                raise ValueError("reply too long")
        if not self.kind.is_task and (
                self.reply is None or not self.reply.strip()):
            raise ValueError("non-task decision requires a reply")
        if self.kind is not DecisionKind.TASK:
            # Plain chat/explanation/audit can continue reading a source, but
            # cannot carry a task shape or request a mutation of a goal.
            read_only = self.kind in (DecisionKind.CHAT, DecisionKind.EXPLANATION, DecisionKind.AUDIT)
            relations = (None, GoalRelation.NEW, GoalRelation.CONTINUE) if read_only else (None, GoalRelation.NEW)
            if self.relation not in relations or (not read_only and any(
                    ref.kind in ("goal", "goal_question") for ref in self.references)):
                raise ValueError("communication kind cannot control an existing goal")
            if self.kind is DecisionKind.CONDITIONAL_TASK:
                if self.relation is not GoalRelation.NEW or self.task_shape is not TaskShape.SCHEDULED:
                    raise ValueError("conditional task requires a new deferred goal")
            elif self.task_shape is not None:
                raise ValueError("non-task communication cannot carry a task shape")
        if self.action is not None and (
                not isinstance(self.action, ActionProposal)
                or self.kind is not DecisionKind.TASK
                or self.task_shape is not TaskShape.DIRECT
                or self.missing_fields
                or self.relation in (GoalRelation.PAUSE, GoalRelation.RESUME, GoalRelation.CANCEL)):
            raise ValueError("action requires a resolved direct task")
        if self.plan_seed is not None and (
                not isinstance(self.plan_seed, ActionProposal) or self.kind is not DecisionKind.TASK
                or self.task_shape is not TaskShape.LONG or self.relation is not GoalRelation.NEW
                or self.missing_fields or self.references or self.action is not None or self.local_effect is not None):
            raise ValueError("plan seed requires a resolved new long task without a direct action")
        if self.local_effect is not None and (
                not isinstance(self.local_effect, LocalEffect) or self.kind is not DecisionKind.TASK):
            raise ValueError("local effect requires a task")
        if self.local_effect is not None and (self.missing_fields or self.relation in (
                GoalRelation.PAUSE, GoalRelation.RESUME, GoalRelation.CANCEL)):
            raise ValueError("local effect requires a resolved operation")


@dataclass(frozen=True, slots=True)
class ExpertProposal:
    """Domain solution candidate; evidence references are not proof of an effect."""

    request: Request = field(repr=False)
    expert_id: str
    action: ActionProposal = field(repr=False)
    evidence: tuple[ContextReference, ...] = field(default=(), repr=False)
    step_hint: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.request, Request):
            raise ValueError("invalid proposal request")
        require_text(self.expert_id, "expert id")
        if not isinstance(self.action, ActionProposal):
            raise ValueError("invalid action proposal")
        require_references(self.evidence)
        if self.step_hint is not None:
            require_text(self.step_hint, "step hint")
