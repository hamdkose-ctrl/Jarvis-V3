"""Stage 08: Core's single persistent goal authority.

Brain proposes a relation and selects a versioned, observed reference. Core alone
reduces state. No scheduling, external effects, language routing or Memory writes.
"""

from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field, replace
import json
from math import isfinite
from enum import StrEnum
import sqlite3
from uuid import uuid4

from .decision import BrainDecision, DecisionKind, GoalRelation, TaskShape, ContractValue, require_value
from .paths import ProfilePaths
from .planning import PlanProposal, describe_plan, reusable_step_candidates, validate_catalog
from .request import (ContextReference, Request, RequestOrigin, require_identifier,
                      require_text, require_references)
from .runtime import Correlation, GoalIdentity, GoalLifecycle, Progress
from .wire import decode_plan_record
from .worker import ArtifactEvidence

GOAL_REFERENCE = "goal"
TERMINAL = frozenset({GoalLifecycle.SUCCEEDED, GoalLifecycle.PARTIAL,
                      GoalLifecycle.FAILED, GoalLifecycle.CANCELLED, GoalLifecycle.UNKNOWN})
RUNNABLE = frozenset({GoalLifecycle.CREATED, GoalLifecycle.RUNNING})
_SCHEMA = 5
_APPLICATION = 0x4A563347
MAX_CARDS = 24


class GoalConflict(ValueError):
    """A stale version, duplicate request or terminal/invalid transition."""


class GoalStorageError(ValueError):
    """The store cannot be trusted; do not reset or reconstruct it silently."""


class EffectStatus(StrEnum):
    INTENT = "intent"
    UNKNOWN = "unknown"
    CONFIRMED = "confirmed"


@dataclass(frozen=True, slots=True)
class EffectRecord:
    """Durable evidence only. An operation ID never grants execution authority."""

    operation_id: str
    goal: GoalIdentity
    step_id: str
    attempt_id: str
    plan_version: int
    capability_id: str
    target_digest: str = field(repr=False)
    status: EffectStatus
    receipt: ContextReference | None = field(default=None, repr=False)

    def __post_init__(self):
        for value in (self.operation_id, self.step_id, self.attempt_id):
            require_identifier(value, "effect identity")
        if (not isinstance(self.goal, GoalIdentity) or type(self.plan_version) is not int
                or self.plan_version < 1 or not isinstance(self.status, EffectStatus)):
            raise ValueError("invalid effect record")
        require_text(self.capability_id, "capability id")
        _require_digest(self.target_digest)
        if (self.status is EffectStatus.CONFIRMED) != isinstance(self.receipt, ContextReference):
            raise ValueError("confirmed effect requires receipt")
        if self.status is not EffectStatus.CONFIRMED and self.receipt is not None:
            raise ValueError("unexpected effect receipt")


@dataclass(frozen=True, slots=True)
class EffectProof:
    """Domain observation tied to the exact durable operation; not authority."""

    operation_id: str
    target_digest: str = field(repr=False)
    receipt: ContextReference = field(repr=False)

    def __post_init__(self):
        require_identifier(self.operation_id, "operation id")
        _require_digest(self.target_digest)
        if not isinstance(self.receipt, ContextReference):
            raise ValueError("effect receipt required")


def _require_digest(value):
    if type(value) is not str or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("invalid effect target digest")


def _create_effect_table(db):
    db.execute("""CREATE TABLE effect_journal(
        operation TEXT PRIMARY KEY,
        goal_id TEXT NOT NULL REFERENCES goals(id),
        step_id TEXT NOT NULL,
        attempt TEXT NOT NULL UNIQUE REFERENCES executions(attempt),
        plan_version INTEGER NOT NULL CHECK(plan_version > 0),
        capability TEXT NOT NULL,
        target_digest TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('intent','unknown','confirmed')),
        receipt TEXT,
        UNIQUE(goal_id, step_id),
        CHECK((status = 'confirmed') = (receipt IS NOT NULL)))""")


class AttemptStatus(StrEnum):
    STARTED = "started"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    INTERRUPTED = "interrupted"


@dataclass(frozen=True, slots=True)
class ExecutionRecord:
    """Historical read attempt, never a second goal lifecycle or permission."""

    attempt_id: str
    goal: GoalIdentity
    plan_version: int
    step_id: str
    request_id: str
    capability_id: str
    status: AttemptStatus
    evidence: ContextReference | None = None
    observed: ContractValue = field(default=None, repr=False)
    problem: str | None = None
    artifact: ArtifactEvidence | None = field(default=None, repr=False)

    def __post_init__(self):
        for value, name in ((self.attempt_id, "attempt"), (self.step_id, "step"),
                            (self.request_id, "request")):
            require_identifier(value, name)
        if (not isinstance(self.goal, GoalIdentity) or type(self.plan_version) is not int
                or self.plan_version < 1 or not isinstance(self.status, AttemptStatus)):
            raise ValueError("invalid execution record")
        require_text(self.capability_id, "capability id")
        expected = ContextReference("core_receipt", self.attempt_id)
        if (self.evidence != expected if self.status is AttemptStatus.ACCEPTED
                else self.evidence is not None):
            raise ValueError("invalid attempt evidence")
        require_value(self.observed)
        if self.status is not AttemptStatus.ACCEPTED and self.observed is not None:
            raise ValueError("unaccepted observation")
        if self.problem is not None:
            from .runtime import require_code
            require_code(self.problem)
            if self.status not in (AttemptStatus.REJECTED, AttemptStatus.INTERRUPTED):
                raise ValueError("unexpected attempt problem")
        if self.artifact is not None and (
                not isinstance(self.artifact, ArtifactEvidence)
                or self.status is not AttemptStatus.ACCEPTED
                or self.artifact.reference != self.observed
                or (self.artifact.owner_id, self.artifact.profile_id, self.artifact.request_id) !=
                   (self.goal.owner_id, self.goal.profile_id, self.request_id)):
            raise ValueError("artifact record scope mismatch")


def _artifact_from_json(raw):
    if raw is None:
        return None
    data = json.loads(raw)
    data["reference"] = ContextReference(**data["reference"])
    return ArtifactEvidence(**data)


def _observation_json(value):
    require_value(value)
    return json.dumps(asdict(value) if isinstance(value, ContextReference) else value,
                      ensure_ascii=True, allow_nan=False, separators=(",", ":"))


def _observation_from_json(raw):
    if raw is None:  # historical record without stored observation
        return None
    value = json.loads(raw)
    if type(value) is dict:
        value = ContextReference(**value)
    require_value(value)
    if value is None:
        raise ValueError("missing accepted observation")
    return value


def _create_attempt_table(db):
    db.execute("""CREATE TABLE executions(
        attempt TEXT PRIMARY KEY,
        goal_id TEXT NOT NULL REFERENCES goals(id),
        plan_version INTEGER NOT NULL CHECK(plan_version > 0),
        step_id TEXT NOT NULL,
        request_id TEXT NOT NULL,
        capability TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('started','accepted','rejected','interrupted')),
        observed TEXT,
        problem TEXT,
        artifact TEXT)""")
    db.execute("CREATE INDEX execution_goal ON executions(goal_id)")


@dataclass(frozen=True, slots=True)
class GoalStep:
    step_id: str
    lifecycle: GoalLifecycle
    evidence: tuple[ContextReference, ...] = field(default=(), repr=False)
    attempt_id: str | None = None
    value: ContractValue = field(default=None, repr=False)

    def __post_init__(self):
        require_identifier(self.step_id, "step id")
        if not isinstance(self.lifecycle, GoalLifecycle):
            raise ValueError("invalid step lifecycle")
        require_references(self.evidence)
        require_value(self.value)
        if self.attempt_id is not None:
            require_identifier(self.attempt_id, "step attempt id")
        if self.lifecycle is GoalLifecycle.RUNNING and self.attempt_id is None:
            raise ValueError("running step requires attempt")
        if self.lifecycle is not GoalLifecycle.RUNNING and self.attempt_id is not None:
            raise ValueError("attempt requires running step")
        if self.lifecycle is not GoalLifecycle.SUCCEEDED and self.value is not None:
            raise ValueError("unaccepted step value")
        if self.lifecycle in (GoalLifecycle.SUCCEEDED, GoalLifecycle.PARTIAL) and not self.evidence:
            raise ValueError("completed step requires evidence")


@dataclass(frozen=True, slots=True)
class GoalState:
    identity: GoalIdentity
    conversation_id: str
    original_request_id: str
    intent: str = field(repr=False)
    task_shape: TaskShape
    lifecycle: GoalLifecycle = GoalLifecycle.CREATED
    version: int = 1
    plan_version: int = 1
    steps: tuple[GoalStep, ...] = ()
    result_reference: ContextReference | None = None
    evidence: tuple[ContextReference, ...] = field(default=(), repr=False)
    result_value: str | int | float | bool | None = field(default=None, repr=False)
    plan: PlanProposal | None = field(default=None, repr=False)
    last_request_id: str | None = field(default=None, repr=False)

    def __post_init__(self):
        if not isinstance(self.identity, GoalIdentity):
            raise ValueError("invalid goal identity")
        require_identifier(self.conversation_id, "conversation id")
        require_identifier(self.original_request_id, "original request id")
        if self.last_request_id is not None:
            require_identifier(self.last_request_id, "last request id")
        require_text(self.intent, "goal intent")
        if not isinstance(self.task_shape, TaskShape) or not isinstance(self.lifecycle, GoalLifecycle):
            raise ValueError("invalid goal type or lifecycle")
        if any(type(v) is not int or v < 1 for v in (self.version, self.plan_version)):
            raise ValueError("invalid goal version")
        if self.plan_version > self.version:
            raise ValueError("invalid plan version")
        if type(self.steps) is not tuple or not all(isinstance(s, GoalStep) for s in self.steps):
            raise ValueError("invalid goal steps")
        if len({s.step_id for s in self.steps}) != len(self.steps):
            raise ValueError("duplicate goal steps")
        require_references(self.evidence)
        if self.plan is not None:
            if (not isinstance(self.plan, PlanProposal) or self.plan.goal != self.identity
                    or self.plan.shape is not self.task_shape
                    or self.plan.base_version >= self.version
                    or self.plan.base_plan_version >= self.plan_version
                    or tuple(s.step_id for s in self.steps) !=
                       tuple(s.step_id for s in self.plan.steps)):
                raise ValueError("invalid persisted plan binding")
        if self.result_reference is not None and not isinstance(self.result_reference, ContextReference):
            raise ValueError("invalid result reference")
        if type(self.result_value) not in (str, int, float, bool, type(None)):
            raise ValueError("invalid result value")
        if type(self.result_value) is float and not isfinite(self.result_value):
            raise ValueError("invalid result number")
        if self.lifecycle in (GoalLifecycle.SUCCEEDED, GoalLifecycle.PARTIAL):
            if not self.evidence or self.result_reference is None:
                raise ValueError("completed goal requires evidence and result reference")
            if self.lifecycle is GoalLifecycle.SUCCEEDED and any(
                    s.lifecycle is not GoalLifecycle.SUCCEEDED for s in self.steps):
                raise ValueError("incomplete step in successful goal")
        elif self.result_reference is not None or self.result_value is not None:
            raise ValueError("unaccepted result")

    @property
    def current_plan(self) -> PlanProposal | None:
        """An intent revision leaves prior evidence visible but invalidates its plan."""
        if self.plan is not None and self.plan.base_plan_version + 1 == self.plan_version:
            return self.plan
        return None

    @property
    def progress(self) -> Progress:
        return Progress(sum(s.lifecycle is GoalLifecycle.SUCCEEDED for s in self.steps),
                        len(self.steps) if self.steps else None)

    @property
    def card(self) -> "GoalCard":
        return GoalCard(self.identity, self.conversation_id, self.intent,
                        self.lifecycle, self.version, self.plan_version)


@dataclass(frozen=True, slots=True)
class GoalCard:
    """Read-only projection, never a grant of permission."""
    identity: GoalIdentity
    conversation_id: str
    intent: str = field(repr=False)
    lifecycle: GoalLifecycle
    version: int
    plan_version: int

    def __post_init__(self):
        if not isinstance(self.identity, GoalIdentity):
            raise ValueError("invalid card identity")
        require_identifier(self.conversation_id, "conversation id")
        require_text(self.intent, "card intent")
        if not isinstance(self.lifecycle, GoalLifecycle) or any(
                type(v) is not int or v < 1 for v in (self.version, self.plan_version)):
            raise ValueError("invalid card state")

    @property
    def reference(self) -> ContextReference:
        return ContextReference(GOAL_REFERENCE, f"{self.identity.goal_id}:{self.version}")


@dataclass(frozen=True, slots=True)
class BrainFeedback:
    """Core's typed reverse clarification, correlated to the original request."""
    request_id: str
    reason: str
    missing_fields: tuple[str, ...]

    def __post_init__(self):
        require_identifier(self.request_id, "request id")
        require_text(self.reason, "reason")
        if type(self.missing_fields) is not tuple or not self.missing_fields:
            raise ValueError("missing clarification fields")
        for name in self.missing_fields:
            require_text(name, "missing field")


@dataclass(frozen=True, slots=True)
class GoalResolution:
    """Exactly one of state or feedback; neither means normal non-goal flow."""
    state: GoalState | None = None
    feedback: BrainFeedback | None = None

    def __post_init__(self):
        if self.state is not None and self.feedback is not None:
            raise ValueError("conflicting goal resolution")

    @property
    def handled(self):
        return self.state is not None or self.feedback is not None


def _encode(state):
    from dataclasses import asdict
    return json.dumps(asdict(state), ensure_ascii=True, allow_nan=False, separators=(",", ":"))


def _decode(raw):
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicate state field")
            obj[key] = value
        return obj

    def invalid_constant(_):
        raise ValueError("invalid state number")

    try:
        data = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_constant)
        from dataclasses import fields
        expected = {f.name for f in fields(GoalState)}
        if (type(data) is not dict or not expected - {"plan", "last_request_id"} <= set(data)
                or not set(data) <= expected):
            raise ValueError("invalid state schema")
        # Stage 08 records had no plan. An additive field preserves those goals.
        data["plan"] = (None if data.get("plan") is None
                        else decode_plan_record(data["plan"]))
        data["identity"] = GoalIdentity(**data["identity"])
        data["task_shape"] = TaskShape(data["task_shape"])
        data["lifecycle"] = GoalLifecycle(data["lifecycle"])
        def references(items):
            if type(items) is not list:
                raise ValueError("invalid stored references")
            return tuple(ContextReference(**item) for item in items)
        if type(data["steps"]) is not list:
            raise ValueError("invalid stored steps")
        if any(type(s) is not dict or not {"step_id", "lifecycle", "evidence"} <= set(s)
               or not set(s) <= {"step_id", "lifecycle", "evidence", "attempt_id", "value"}
               for s in data["steps"]):
            raise ValueError("invalid stored step fields")
        data["steps"] = tuple(GoalStep(step_id=s["step_id"],
                                lifecycle=GoalLifecycle(s["lifecycle"]),
                                evidence=references(s["evidence"]), attempt_id=s.get("attempt_id"),
                                value=ContextReference(**s["value"]) if type(s.get("value")) is dict
                                      else s.get("value")) for s in data["steps"])
        data["evidence"] = references(data["evidence"])
        if data["result_reference"] is not None:
            data["result_reference"] = ContextReference(**data["result_reference"])
        return GoalState(**data)
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError, RecursionError):
        raise GoalStorageError("invalid persisted goal") from None


def _reduce(state: GoalState, relation: GoalRelation, intent: str) -> GoalState:
    """Pure lifecycle reducer. A plan revision invalidates every older proposal."""
    if state.lifecycle in TERMINAL:
        raise GoalConflict("terminal_goal")
    next_state = state.lifecycle
    plan_version = state.plan_version
    new_intent = state.intent
    if relation is GoalRelation.PAUSE:
        if next_state not in (GoalLifecycle.CREATED, GoalLifecycle.RUNNING, GoalLifecycle.WAITING):
            raise GoalConflict("invalid_pause")
        next_state = GoalLifecycle.PAUSED
    elif relation is GoalRelation.RESUME:
        if next_state is not GoalLifecycle.PAUSED:
            raise GoalConflict("invalid_resume")
        next_state = GoalLifecycle.CREATED
    elif relation is GoalRelation.CANCEL:
        next_state = GoalLifecycle.CANCELLED
    elif relation in (GoalRelation.ADD, GoalRelation.CHANGE):
        # 09 owns plan construction. Preserve existing evidence; don't invent steps.
        new_intent = state.intent + "\n" + intent if relation is GoalRelation.ADD else intent
        plan_version += 1
    elif relation is GoalRelation.CONTINUE:
        if next_state is GoalLifecycle.PAUSED:
            raise GoalConflict("paused_goal_requires_resume")
    else:
        raise GoalConflict("invalid_relation")
    # Stop accepting old attempts across pause/cancel/revision. A physical
    # worker might still be active; the scheduler retains its reservation.
    # Until reconciliation is available, an interrupted attempt is not retried.
    steps = state.steps
    if relation in (GoalRelation.PAUSE, GoalRelation.CANCEL, GoalRelation.ADD, GoalRelation.CHANGE):
        steps = tuple(replace(step, lifecycle=GoalLifecycle.UNKNOWN, attempt_id=None)
                      if step.lifecycle is GoalLifecycle.RUNNING else step for step in steps)
    return replace(state, lifecycle=next_state, intent=new_intent, steps=steps,
                   version=state.version + 1, plan_version=plan_version)


class GoalCore:
    """Core-owned SQLite goal store; no arbitrary public state replacement."""

    def __init__(self, profile: ProfilePaths, *, owner_id="local"):
        if not isinstance(profile, ProfilePaths):
            raise ValueError("trusted profile required")
        require_text(owner_id, "owner id")
        self._profile = profile
        self._owner_id = owner_id
        self._profile_id = profile.root.name
        self._path = profile.data_dir / "goals.sqlite3"

    def _scope(self, request, origin):
        if not isinstance(origin, RequestOrigin):
            raise ValueError("trusted origin required")
        origin.check(request)
        if (request.owner_id, request.profile_id) != (self._owner_id, self._profile_id):
            raise ValueError("goal owner/profile mismatch")

    @contextmanager
    def _transaction(self, *, write=False):
        self._profile.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            with closing(sqlite3.connect(self._path, timeout=5, isolation_level=None)) as db:
                if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                    raise GoalStorageError("unsupported goal journal")
                db.execute("PRAGMA synchronous = FULL")
                db.execute("PRAGMA foreign_keys = ON")
                db.execute("PRAGMA secure_delete = ON")
                # A new database needs a write transaction; existing reads do not.
                fresh = db.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA
                db.execute("BEGIN IMMEDIATE" if write or fresh else "BEGIN")
                try:
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                    app = db.execute("PRAGMA application_id").fetchone()[0]
                    if version == 0 and app == 0:
                        if db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                            raise GoalStorageError("unknown goal database")
                        db.execute("CREATE TABLE scope(owner TEXT NOT NULL, profile TEXT NOT NULL)")
                        db.execute("INSERT INTO scope VALUES (?, ?)", (self._owner_id, self._profile_id))
                        db.execute("""CREATE TABLE goals(
                            id TEXT PRIMARY KEY, conversation TEXT NOT NULL,
                            version INTEGER NOT NULL CHECK(version > 0), state TEXT NOT NULL)""")
                        db.execute("CREATE INDEX goal_conversation ON goals(conversation)")
                        db.execute("""CREATE TABLE mutations(
                            request_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL REFERENCES goals(id))""")
                        _create_attempt_table(db)
                        _create_effect_table(db)
                        db.execute(f"PRAGMA application_id = {_APPLICATION}")
                        db.execute(f"PRAGMA user_version = {_SCHEMA}")
                    elif version == 1 and app == _APPLICATION:
                        # Add history without inventing receipts for legacy attempts.
                        if db.execute("SELECT owner, profile FROM scope").fetchall() != [
                                (self._owner_id, self._profile_id)]:
                            raise GoalStorageError("goal database scope mismatch")
                        _create_attempt_table(db)
                        _create_effect_table(db)
                        db.execute(f"PRAGMA user_version = {_SCHEMA}")
                    elif version in (2, 3, 4) and app == _APPLICATION:
                        if db.execute("SELECT owner, profile FROM scope").fetchall() != [
                                (self._owner_id, self._profile_id)]:
                            raise GoalStorageError("goal database scope mismatch")
                        if version == 2:
                            db.execute("ALTER TABLE executions ADD COLUMN observed TEXT")
                            db.execute("ALTER TABLE executions ADD COLUMN problem TEXT")
                        if version < 4:
                            db.execute("ALTER TABLE executions ADD COLUMN artifact TEXT")
                        _create_effect_table(db)
                        db.execute(f"PRAGMA user_version = {_SCHEMA}")
                    elif version != _SCHEMA or app != _APPLICATION:
                        raise GoalStorageError("unsupported goal database")
                    if db.execute("SELECT owner, profile FROM scope").fetchall() != [
                            (self._owner_id, self._profile_id)]:
                        raise GoalStorageError("goal database scope mismatch")
                    yield db
                    db.commit()
                except BaseException:
                    db.rollback()
                    raise
        except sqlite3.Error:
            raise GoalStorageError("goal database unavailable") from None

    def _row(self, row):
        if row is None:
            raise GoalConflict("unknown_goal")
        goal_id, conversation, version, raw = row
        state = _decode(raw)
        if (state.identity.goal_id, state.conversation_id, state.version,
                state.identity.owner_id, state.identity.profile_id) != (
                goal_id, conversation, version, self._owner_id, self._profile_id):
            raise GoalStorageError("goal row identity mismatch")
        return state

    def _read(self, db, goal_id):
        return self._row(db.execute(
            "SELECT id, conversation, version, state FROM goals WHERE id=?", (goal_id,)).fetchone())

    def _no_duplicate(self, db, request_id):
        if db.execute("SELECT 1 FROM mutations WHERE request_id=?", (request_id,)).fetchone():
            raise GoalConflict("duplicate_request")

    def _insert(self, db, state, request_id):
        self._no_duplicate(db, request_id)
        db.execute("INSERT INTO goals VALUES (?, ?, ?, ?)",
                   (state.identity.goal_id, state.conversation_id, state.version, _encode(state)))
        db.execute("INSERT INTO mutations VALUES (?, ?)", (request_id, state.identity.goal_id))

    def _cas(self, db, old, new, request_id):
        self._no_duplicate(db, request_id)
        self._write_state(db, old, new)
        db.execute("INSERT INTO mutations VALUES (?, ?)", (request_id, old.identity.goal_id))

    def _write_state(self, db, old, new):
        """One CAS implementation for user mutations and their plan continuation."""
        if new.identity != old.identity or new.version != old.version + 1:
            raise GoalConflict("invalid_goal_transition")
        result = db.execute("UPDATE goals SET version=?, state=? WHERE id=? AND version=?",
                            (new.version, _encode(new), old.identity.goal_id, old.version))
        if result.rowcount != 1:
            raise GoalConflict("stale_goal")
        # Cancellation/revision invalidates a claim. Keep its historical record;
        # never reclassify an already accepted or rejected observation.
        surviving = {s.attempt_id for s in new.steps if s.attempt_id is not None}
        for step in old.steps:
            if step.attempt_id is not None and step.attempt_id not in surviving:
                # An intent without a committed receipt is uncertain even when a
                # user cancels or the process exits. Never remove its operation ID.
                effect = db.execute("SELECT status FROM effect_journal WHERE attempt=?",
                                    (step.attempt_id,)).fetchone()
                if effect is not None:
                    successor = next((s for s in new.steps if s.step_id == step.step_id), None)
                    if effect[0] == EffectStatus.CONFIRMED:
                        if successor is None or successor.lifecycle is not GoalLifecycle.SUCCEEDED:
                            raise GoalConflict("confirmed_effect_requires_accepted_state")
                    elif successor is None or successor.lifecycle is not GoalLifecycle.UNKNOWN:
                        raise GoalConflict("unconfirmed_effect_requires_unknown")
                    db.execute("UPDATE effect_journal SET status=? WHERE attempt=? AND status=?",
                               (EffectStatus.UNKNOWN, step.attempt_id, EffectStatus.INTENT))
                db.execute("UPDATE executions SET status=?, problem=? "
                           "WHERE attempt=? AND goal_id=? AND status=?",
                           (AttemptStatus.INTERRUPTED, "attempt_interrupted", step.attempt_id,
                            old.identity.goal_id, AttemptStatus.STARTED))

    def _start_record(self, db, trace, capability_id):
        db.execute("INSERT INTO executions(attempt, goal_id, plan_version, step_id, "
                   "request_id, capability, status) VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (trace.attempt_id, trace.goal.goal_id, trace.plan_version, trace.step_id,
                    trace.request_id, capability_id, AttemptStatus.STARTED))

    def _record_effect_intent(self, db, trace, capability, target_digest):
        """Private storage hook for the future authorized physical effect fence.

        Must be called in a write transaction after live permission, lease and
        plan checks. Commit before the physical call. This is not a dispatch API.
        """
        from .capability import Capability, EffectKind
        _require_digest(target_digest)
        if (not isinstance(trace, Correlation) or trace.goal is None
                or trace.step_id is None or trace.attempt_id is None
                or not isinstance(capability, Capability)
                or capability.effect_kind is EffectKind.READ_ONLY):
            raise GoalConflict("effect_claim_required")
        state = self._read(db, trace.goal.goal_id)
        action = self._planned_action(state, trace.step_id)
        if (state.identity != trace.goal or state.plan_version != trace.plan_version
                or state.lifecycle not in RUNNABLE or state.current_plan is None
                or state.current_plan.request_id != trace.request_id
                or action.capability_id != capability.capability_id
                or not any(s.step_id == trace.step_id and s.attempt_id == trace.attempt_id
                           and s.lifecycle is GoalLifecycle.RUNNING for s in state.steps)):
            raise GoalConflict("stale_effect_claim")
        if db.execute("SELECT 1 FROM executions WHERE attempt=? AND goal_id=? AND step_id=? "
                      "AND plan_version=? AND capability=? AND request_id=? AND status=?",
                      (trace.attempt_id, trace.goal.goal_id, trace.step_id, trace.plan_version,
                       capability.capability_id, trace.request_id, AttemptStatus.STARTED)).fetchone() is None:
            raise GoalConflict("missing_effect_attempt")
        if db.execute("SELECT 1 FROM effect_journal WHERE goal_id=? AND step_id=?",
                      (trace.goal.goal_id, trace.step_id)).fetchone() is not None:
            raise GoalConflict("effect_already_recorded")
        operation = uuid4().hex
        db.execute("INSERT INTO effect_journal VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                   (operation, trace.goal.goal_id, trace.step_id, trace.attempt_id,
                    trace.plan_version, capability.capability_id, target_digest, EffectStatus.INTENT))
        return operation

    def effect_records(self, goal_id, conversation_id, request: Request, *, origin):
        """Scoped read-only history. No receipt is inferred from an intent."""
        self._scope(request, origin)
        require_identifier(goal_id, "goal id")
        require_identifier(conversation_id, "conversation id")
        with self._transaction() as db:
            state = self._read(db, goal_id)
            if state.conversation_id != conversation_id:
                raise GoalConflict("goal_conversation_mismatch")
            rows = db.execute("SELECT operation, step_id, attempt, plan_version, capability, "
                              "target_digest, status, receipt FROM effect_journal WHERE goal_id=?",
                              (goal_id,))
            try:
                return tuple(EffectRecord(op, state.identity, step, attempt, version, capability,
                                          digest, EffectStatus(status),
                                          None if raw is None else ContextReference(**json.loads(raw)))
                             for op, step, attempt, version, capability, digest, status, raw in rows)
            except (TypeError, ValueError, KeyError):
                raise GoalStorageError("invalid effect record") from None

    def _finish_record(self, db, trace, capability_id, status, *,
                       observed=None, problem=None, artifact=None, effect_receipt=None):
        # Only the trusted domain verification boundary may provide this receipt.
        # No effect dispatch/reconciliation is enabled in this preparation slice.
        effect = db.execute("SELECT status, operation, target_digest, goal_id, step_id, "
                            "plan_version, capability FROM effect_journal WHERE attempt=?",
                            (trace.attempt_id,)).fetchone()
        if effect is None:
            if effect_receipt is not None:
                raise GoalConflict("effect_intent_missing")
        elif (effect[0] != EffectStatus.INTENT or status is not AttemptStatus.ACCEPTED
                or not isinstance(effect_receipt, EffectProof)
                or (effect_receipt.operation_id, effect_receipt.target_digest, trace.goal.goal_id,
                    trace.step_id, trace.plan_version, capability_id) != effect[1:]):
            raise GoalConflict("effect_reconciliation_required")
        if status is AttemptStatus.ACCEPTED:
            if observed is None or problem is not None:
                raise GoalConflict("missing_accepted_observation")
        elif status is AttemptStatus.REJECTED:
            if observed is not None or problem is None:
                raise GoalConflict("invalid_rejected_observation")
            from .runtime import require_code
            require_code(problem)
        else:
            raise GoalConflict("invalid_attempt_completion")
        if isinstance(observed, ContextReference):
            if (not isinstance(artifact, ArtifactEvidence) or artifact.reference != observed
                    or (artifact.owner_id, artifact.profile_id, artifact.request_id) !=
                       (trace.owner_id, trace.profile_id, trace.request_id)):
                raise GoalConflict("unverified_artifact")
        elif artifact is not None:
            raise GoalConflict("unexpected_artifact")
        # Complete all validation before modifying either durable row. A caught
        # invalid receipt cannot leave the intent spuriously confirmed.
        result = db.execute(
            "UPDATE executions SET status=?, observed=?, problem=?, artifact=? "
            "WHERE attempt=? AND goal_id=? AND plan_version=? "
            "AND step_id=? AND request_id=? AND capability=? AND status=?",
            (status, None if observed is None else _observation_json(observed), problem,
             None if artifact is None else json.dumps(asdict(artifact), ensure_ascii=True),
             trace.attempt_id, trace.goal.goal_id, trace.plan_version, trace.step_id,
             trace.request_id, capability_id, AttemptStatus.STARTED))
        if result.rowcount != 1:
            raise GoalConflict("missing_or_closed_execution")
        if effect is not None:
            updated = db.execute("UPDATE effect_journal SET status=?, receipt=? "
                                 "WHERE operation=? AND status=?",
                                 (EffectStatus.CONFIRMED,
                                  json.dumps(asdict(effect_receipt.receipt), ensure_ascii=True),
                                  effect[1], EffectStatus.INTENT))
            if updated.rowcount != 1:
                raise GoalStorageError("effect receipt commit mismatch")

    def execution_records(self, goal_id, conversation_id, request: Request, *, origin):
        """Read-only, scoped historical evidence; never schedules or authorizes."""
        self._scope(request, origin)
        require_identifier(goal_id, "goal id")
        require_identifier(conversation_id, "conversation id")
        with self._transaction() as db:
            state = self._read(db, goal_id)
            if state.conversation_id != conversation_id:
                raise GoalConflict("goal_conversation_mismatch")
            rows = db.execute(
                "SELECT attempt, plan_version, step_id, request_id, capability, status, observed, problem, artifact "
                "FROM executions WHERE goal_id=? ORDER BY rowid", (goal_id,))
            try:
                return tuple(ExecutionRecord(attempt, state.identity, plan, step, req, cap,
                               AttemptStatus(status),
                               ContextReference("core_receipt", attempt)
                               if status == AttemptStatus.ACCEPTED else None,
                               _observation_from_json(observed), problem, _artifact_from_json(artifact))
                             for attempt, plan, step, req, cap, status, observed, problem, artifact in rows)
            except (TypeError, ValueError, KeyError, AttributeError):
                raise GoalStorageError("invalid execution record") from None

    def recover_after_process_exit(self) -> int:
        """Startup only, while the application's exclusive profile lock is held.

        A previous process's durable RUNNING claim is not proof of completion.
        Retain accepted siblings and terminal user decisions. Never dispatch here.
        """
        if not self._path.exists():
            return 0
        with self._transaction(write=True) as db:
            states = [self._row(row) for row in db.execute(
                "SELECT id, conversation, version, state FROM goals")]
            recovered = 0
            for old in states:
                if not any(s.lifecycle is GoalLifecycle.RUNNING for s in old.steps):
                    continue
                steps = tuple(replace(s, lifecycle=GoalLifecycle.UNKNOWN, attempt_id=None)
                              if s.lifecycle is GoalLifecycle.RUNNING else s for s in old.steps)
                if old.lifecycle in RUNNABLE and old.current_plan is not None:
                    self._commit_read_steps(db, old, steps)
                else:
                    lifecycle = (GoalLifecycle.UNKNOWN if old.lifecycle is GoalLifecycle.RUNNING
                                 else old.lifecycle)
                    self._write_state(db, old, replace(old, steps=steps, lifecycle=lifecycle,
                                                     version=old.version + 1))
                recovered += 1
            # A journal intent can never survive an abandoned claim as runnable.
            if db.execute("SELECT 1 FROM effect_journal WHERE status=? LIMIT 1",
                          (EffectStatus.INTENT,)).fetchone() is not None:
                raise GoalStorageError("orphaned effect intent")
            if db.execute("SELECT 1 FROM executions WHERE status=? LIMIT 1",
                          (AttemptStatus.STARTED,)).fetchone() is not None:
                raise GoalStorageError("orphaned execution record")
            return recovered

    def cards(self, conversation_id, request: Request, *, origin: RequestOrigin):
        self._scope(request, origin)
        require_identifier(conversation_id, "conversation id")
        if not self._path.exists():
            return ()
        with self._transaction() as db:
            rows = db.execute("SELECT id, conversation, version, state FROM goals "
                              "WHERE conversation=? ORDER BY id", (conversation_id,))
            # Stable order, not most-recent selection. Terminal cards may be shown for status.
            states = [self._row(row) for row in rows]
        states.sort(key=lambda s: s.lifecycle in TERMINAL)
        return tuple(s.card for s in states[:MAX_CARDS])

    def read(self, goal_id, conversation_id, request: Request, *, origin: RequestOrigin):
        self._scope(request, origin)
        require_identifier(goal_id, "goal id")
        require_identifier(conversation_id, "conversation id")
        with self._transaction() as db:
            state = self._read(db, goal_id)
            if state.conversation_id != conversation_id:
                raise GoalConflict("goal_conversation_mismatch")
            return state

    def _feedback(self, request, reason, fields=("goal",)):
        return GoalResolution(feedback=BrainFeedback(request.request_id, reason, fields))

    def resolve(self, decision: BrainDecision, conversation_id, *, origin: RequestOrigin,
                cards: tuple[GoalCard, ...]) -> GoalResolution:
        """Consume an already-decoded decision exactly once; never reclassify it."""
        if not isinstance(decision, BrainDecision):
            raise ValueError("trusted decision envelope required")
        request = decision.request
        self._scope(request, origin)
        require_identifier(conversation_id, "conversation id")
        if type(cards) is not tuple or not all(isinstance(c, GoalCard) and
                (c.identity.owner_id, c.identity.profile_id, c.conversation_id) ==
                (self._owner_id, self._profile_id, conversation_id)
                and c.reference in origin.available_references for c in cards):
            raise ValueError("untrusted goal cards")
        if decision.kind is not DecisionKind.TASK:
            return GoalResolution()
        relation = decision.relation
        refs = tuple(ref for ref in decision.references if ref.kind == GOAL_REFERENCE)
        selected = tuple(ref for ref in request.context if ref.kind == GOAL_REFERENCE)
        if selected and (len(selected) != 1 or refs != selected):
            return self._feedback(request, "goal_selection_required")
        if relation is GoalRelation.NEW and not refs:
            if decision.task_shape is TaskShape.DIRECT or decision.task_shape is None:
                return GoalResolution()
            if decision.missing_fields:
                return self._feedback(request, "missing_data", decision.missing_fields)
            state = GoalState(GoalIdentity(uuid4().hex, self._owner_id, self._profile_id),
                              conversation_id, request.request_id, decision.intent, decision.task_shape)
            try:
                with self._transaction(write=True) as db:
                    self._insert(db, state, request.request_id)
            except GoalConflict as error:
                return self._feedback(request, str(error))
            return GoalResolution(state=state)
        if relation is GoalRelation.CONTINUE and not refs and (
                decision.references or "reference" in decision.missing_fields):
            # A prior source question is not automatically a goal question.
            return GoalResolution()
        if decision.missing_fields:
            return self._feedback(request, "missing_data", decision.missing_fields)
        if relation in (None, GoalRelation.NEW):
            return self._feedback(request, "invalid_goal_relation")
        if len(refs) != 1:
            return self._feedback(request, "goal_selection_required")
        card = next((item for item in cards if item.reference == refs[0]), None)
        if card is None:
            return self._feedback(request, "unobserved_goal")
        return self._apply_card(request, card, relation, decision.intent)

    def _apply_card(self, request, card, relation, intent):
        try:
            with self._transaction(write=True) as db:
                old = self._read(db, card.identity.goal_id)
                if old.card != card:
                    raise GoalConflict("stale_goal")
                new = replace(_reduce(old, relation, intent), last_request_id=request.request_id)
                self._cas(db, old, new, request.request_id)
        except GoalConflict as error:
            return self._feedback(request, str(error))
        return GoalResolution(state=new)

    def control(self, request: Request, card: GoalCard, relation: GoalRelation, *,
                origin: RequestOrigin, conversation_id: str):
        """Typed UI control; no semantic classification or Worker dispatch."""
        self._scope(request, origin)
        require_identifier(conversation_id, "conversation id")
        if not isinstance(relation, GoalRelation) or relation not in (
                GoalRelation.PAUSE, GoalRelation.RESUME, GoalRelation.CANCEL):
            raise ValueError("unsupported typed control")
        if request.ui is None or request.ui.action_id != "goal." + relation.value:
            raise ValueError("typed control identity mismatch")
        if not isinstance(card, GoalCard) or (card.identity.owner_id, card.identity.profile_id,
                card.conversation_id) != (self._owner_id, self._profile_id, conversation_id):
            raise ValueError("goal control scope mismatch")
        if request.context != (card.reference,):
            return self._feedback(request, "goal_selection_required")
        return self._apply_card(request, card, relation, card.intent)

    def assert_runnable(self, card: GoalCard, request: Request, *, origin: RequestOrigin):
        """Core fence for a later execution proposal, not an effect lease or dispatcher."""
        if not isinstance(card, GoalCard):
            raise ValueError("goal card required")
        state = self.read(card.identity.goal_id, card.conversation_id, request, origin=origin)
        if state.card != card or state.lifecycle not in RUNNABLE:
            raise GoalConflict("goal_not_runnable")
        return state

    def install_plan(self, proposal: PlanProposal, request: Request, conversation_id: str,
                     *, origin: RequestOrigin, hub, expected_expert_id=None,
                     revalidated_step_ids: tuple[str, ...] = ()):
        """Commit a proposal to the same GoalState, after the existing goal mutation.

        The trusted Core caller supplies only evidence ids independently revalidated
        against the goal's present scope and domain acceptance rules. Planner output
        itself never supplies those ids. This method neither executes nor accepts results.
        """
        self._scope(request, origin)
        require_identifier(conversation_id, "conversation id")
        if not isinstance(proposal, PlanProposal) or type(revalidated_step_ids) is not tuple:
            raise ValueError("invalid plan installation")
        for key in revalidated_step_ids:
            require_identifier(key, "revalidated step")
        if len(set(revalidated_step_ids)) != len(revalidated_step_ids):
            raise ValueError("duplicate revalidated step")
        validate_catalog(proposal, hub, available_references=origin.available_references,
                         expected_expert_id=expected_expert_id)
        with self._transaction(write=True) as db:
            old = self._read(db, proposal.goal.goal_id)
            if (old.conversation_id != conversation_id or proposal.shape is not old.task_shape
                    or not proposal.matches_snapshot(old.identity, old.version, old.plan_version,
                                                     old.lifecycle, request)):
                raise GoalConflict("stale_or_wrong_plan")
            # A proposal cannot create a new authorized goal or reuse an unrelated request.
            linked = db.execute("SELECT goal_id FROM mutations WHERE request_id=?",
                                (request.request_id,)).fetchone()
            if (linked != (old.identity.goal_id,)
                    or request.request_id != (old.last_request_id or old.original_request_id)
                    or (old.plan is not None and old.plan.request_id == request.request_id)):
                raise GoalConflict("plan_request_not_linked")
            if db.execute("SELECT 1 FROM effect_journal WHERE goal_id=? AND status IN (?, ?) LIMIT 1",
                          (old.identity.goal_id, EffectStatus.INTENT, EffectStatus.UNKNOWN)).fetchone():
                raise GoalConflict("effect_reconciliation_required")
            accepted = {step.step_id: step for step in old.steps
                        if step.lifecycle is GoalLifecycle.SUCCEEDED and step.evidence}
            if not set(revalidated_step_ids) <= accepted.keys():
                raise GoalConflict("unaccepted_plan_evidence")
            keep = ()
            if old.plan is not None:
                keep = reusable_step_candidates(old.plan, proposal, revalidated_step_ids)
                # Until effect reconciliation exists, don't lose uncertain execution
                # state or allow completed effectful work to be blindly repeated.
                from .capability import EffectKind
                previous = {step.step_id: step for step in old.plan.steps}
                for step in old.steps:
                    if step.lifecycle is GoalLifecycle.CREATED or step.step_id in keep:
                        continue
                    if (step.lifecycle is not GoalLifecycle.SUCCEEDED
                            or hub.get(previous[step.step_id].action.capability_id).effect_kind
                               is not EffectKind.READ_ONLY):
                        raise GoalConflict("plan_revision_requires_reconciliation")
            elif revalidated_step_ids or old.steps:
                raise GoalConflict("unbound_plan_evidence")
            steps = tuple(accepted[step.step_id] if step.step_id in keep else
                          GoalStep(step.step_id, GoalLifecycle.CREATED)
                          for step in proposal.steps)
            new = replace(old, version=old.version + 1, plan_version=old.plan_version + 1,
                          plan=proposal, steps=steps)
            self._write_state(db, old, new)
            return new

    def assert_plan_current(self, correlation: Correlation, conversation_id: str,
                            request: Request, *, origin: RequestOrigin):
        """Live goal/plan fence only; stage 10 owns attempt/lease/start validation."""
        if (not isinstance(correlation, Correlation) or correlation.goal is None
                or correlation.step_id is None or correlation.attempt_id is None
                or (correlation.request_id, correlation.session_id,
                    correlation.owner_id, correlation.profile_id) !=
                   (request.request_id, request.session_id, request.owner_id, request.profile_id)):
            raise GoalConflict("invalid_plan_correlation")
        state = self.read(correlation.goal.goal_id, conversation_id, request, origin=origin)
        if (state.identity != correlation.goal or state.lifecycle not in RUNNABLE
                or state.current_plan is None or state.plan_version != correlation.plan_version
                or request.request_id != (state.last_request_id or state.original_request_id)
                or not any(step.step_id == correlation.step_id for step in state.steps)):
            raise GoalConflict("stale_or_inactive_plan")
        return state

    def _planned_action(self, state, step_id):
        if state.current_plan is None:
            raise GoalConflict("stale_or_inactive_plan")
        step = next((s for s in state.current_plan.steps if s.step_id == step_id), None)
        if step is None:
            raise GoalConflict("unknown_step")
        outputs = {s.step_id: s.value for s in state.steps
                   if s.lifecycle is GoalLifecycle.SUCCEEDED}
        # Old evidence-only records cannot bind a value which was never stored.
        if any(outputs.get(binding.source_step_id) is None for binding in step.inputs):
            raise GoalConflict("dependency_output_unavailable")
        return step.bind_action(outputs)

    def claim_read_step(self, candidate, lease, book, authorization, conversation_id, *,
                        origin: RequestOrigin, catalog):
        """Atomic claim in the single Core CAS; initially read-only.

        The caller must obtain authorization through the existing Core permission
        path. Effectful workers are not dispatched by this preparation until the
        real domain adapters implement the effect-boundary fence.
        """
        from .capability import EffectKind
        from .core import Authorization
        from .scheduler import candidate_current, Lease, ReadyCandidate, ReservationBook
        if (not isinstance(candidate, ReadyCandidate) or not isinstance(lease, Lease)
                or not isinstance(book, ReservationBook)
                or not isinstance(authorization, Authorization)):
            raise GoalConflict("invalid_step_claim")
        request = authorization.request
        self._scope(request, origin)
        require_identifier(conversation_id, "conversation id")
        trace = lease.correlation
        if trace != Correlation.from_request(
                request, goal=candidate.goal, plan_version=candidate.plan_version,
                step_id=candidate.step_id, attempt_id=trace.attempt_id):
            raise GoalConflict("step_correlation_mismatch")
        if (authorization.scope.owner_id, authorization.scope.profile_id,
                authorization.scope.session_id) != (request.owner_id, request.profile_id,
                                                     request.session_id):
            raise GoalConflict("step_scope_mismatch")
        with self._transaction(write=True) as db:
            old = self._read(db, candidate.goal.goal_id)
            if (old.conversation_id != conversation_id or not candidate_current(candidate, old)
                    or old.current_plan.request_id != request.request_id or not book.valid(lease)):
                raise GoalConflict("stale_step_claim")
            action = self._planned_action(old, candidate.step_id)
            capability = catalog.hub.validate(action)
            if (capability.effect_kind is not EffectKind.READ_ONLY
                    or authorization.capability != capability
                    or authorization.proposal.capability_id != action.capability_id
                    or not action.matches_arguments(authorization.proposal.arguments)):
                raise GoalConflict("step_authorization_mismatch")
            steps = tuple(replace(s, lifecycle=GoalLifecycle.RUNNING, attempt_id=trace.attempt_id)
                          if s.step_id == trace.step_id else s for s in old.steps)
            new = replace(old, lifecycle=GoalLifecycle.RUNNING, steps=steps,
                          version=old.version + 1)
            self._start_record(db, trace, capability.capability_id)
            self._write_state(db, old, new)
            return new

    def _claimed_step(self, db, lease, request, conversation_id):
        trace = lease.correlation
        state = self._read(db, trace.goal.goal_id)
        if (state.identity != trace.goal or state.conversation_id != conversation_id
                or state.lifecycle not in RUNNABLE or state.current_plan is None
                or state.plan_version != trace.plan_version
                or state.current_plan.request_id != request.request_id
                or trace != Correlation.from_request(request, goal=state.identity,
                    plan_version=state.plan_version, step_id=trace.step_id,
                    attempt_id=trace.attempt_id)):
            raise GoalConflict("stale_or_inactive_attempt")
        step = next((s for s in state.steps if s.step_id == trace.step_id), None)
        if (step is None or step.lifecycle is not GoalLifecycle.RUNNING
                or step.attempt_id != trace.attempt_id):
            raise GoalConflict("stale_or_inactive_attempt")
        return state, step

    def assert_read_claim(self, lease, book, request, conversation_id, *, origin):
        self._scope(request, origin)
        with self._transaction() as db:
            state, _ = self._claimed_step(db, lease, request, conversation_id)
            if not book.valid(lease):
                raise GoalConflict("expired_attempt")
            return state

    def finish_read_step(self, lease, book, authorization, outcome, conversation_id, *,
                         origin, catalog):
        """Accept only the existing Worker boundary's matching Receipt.

        Called once the actual Worker returned. Non-receipts are failures,
        never fabricated evidence. No retry or external effect is implemented here.
        """
        from .capability import EffectKind
        from .core import Authorization
        from .worker import Receipt
        if not isinstance(authorization, Authorization):
            raise GoalConflict("invalid_step_authorization")
        request = authorization.request
        self._scope(request, origin)
        with self._transaction(write=True) as db:
            old, step = self._claimed_step(db, lease, request, conversation_id)
            if not book.valid(lease):
                raise GoalConflict("expired_attempt")
            action = self._planned_action(old, step.step_id)
            capability = catalog.hub.validate(action)
            if (capability.effect_kind is not EffectKind.READ_ONLY
                    or authorization.capability != capability
                    or authorization.proposal.capability_id != action.capability_id
                    or not action.matches_arguments(authorization.proposal.arguments)):
                raise GoalConflict("step_authorization_mismatch")
            accepted = (isinstance(outcome, Receipt) and outcome.authorization == authorization
                        and outcome.observed is not None
                        and capability.result_kind.accepts(outcome.observed)
                        and outcome.verified_observation())
            self._finish_record(db, lease.correlation, capability.capability_id,
                                AttemptStatus.ACCEPTED if accepted else AttemptStatus.REJECTED,
                                observed=outcome.observed if accepted else None,
                                problem=None if accepted else "worker_result_not_accepted",
                                artifact=outcome.artifact if accepted else None)
            evidence = (ContextReference("core_receipt", lease.correlation.attempt_id),) if accepted else ()
            finished = replace(step, lifecycle=GoalLifecycle.SUCCEEDED if accepted else GoalLifecycle.FAILED,
                               attempt_id=None, evidence=evidence,
                               value=outcome.observed if accepted else None)
            steps = tuple(finished if s.step_id == step.step_id else s for s in old.steps)
            return self._commit_read_steps(db, old, steps)

    def _commit_read_steps(self, db, old, steps):
        from .scheduler import ready_candidates
        new = replace(old, steps=steps, version=old.version + 1,
                      lifecycle=GoalLifecycle.RUNNING)
        if all(s.lifecycle is GoalLifecycle.SUCCEEDED for s in steps):
            lifecycle = GoalLifecycle.SUCCEEDED
        elif ready_candidates(new) or any(s.lifecycle is GoalLifecycle.RUNNING for s in steps):
            lifecycle = GoalLifecycle.RUNNING
        elif any(s.lifecycle is GoalLifecycle.UNKNOWN for s in steps):
            lifecycle = GoalLifecycle.UNKNOWN
        elif any(s.lifecycle is GoalLifecycle.SUCCEEDED for s in steps):
            lifecycle = GoalLifecycle.PARTIAL
        else:
            lifecycle = GoalLifecycle.FAILED
        if lifecycle in (GoalLifecycle.SUCCEEDED, GoalLifecycle.PARTIAL):
            new = replace(new, lifecycle=lifecycle,
                          evidence=tuple(ref for s in steps for ref in s.evidence),
                          result_reference=ContextReference("goal_receipt", old.identity.goal_id))
        else:
            new = replace(new, lifecycle=lifecycle)
        self._write_state(db, old, new)
        return new

    def abandon_read_step(self, lease, book, request, conversation_id, *, origin, catalog):
        """Only after actual read-only Worker exit; never accept its late result."""
        from .capability import EffectKind
        self._scope(request, origin)
        if not book.contains(lease):
            raise GoalConflict("unknown_reservation")
        with self._transaction(write=True) as db:
            old, step = self._claimed_step(db, lease, request, conversation_id)
            action = self._planned_action(old, step.step_id)
            capability = catalog.hub.validate(action)
            if capability.effect_kind is not EffectKind.READ_ONLY:
                raise GoalConflict("effect_reconciliation_required")
            self._finish_record(db, lease.correlation, capability.capability_id, AttemptStatus.REJECTED,
                                problem="attempt_abandoned")
            steps = tuple(replace(s, lifecycle=GoalLifecycle.FAILED, attempt_id=None)
                          if s.step_id == step.step_id else s for s in old.steps)
            return self._commit_read_steps(db, old, steps)

    def record_direct(self, receipt, conversation_id, *, origin: RequestOrigin):
        """Record an accepted non-reflex short result, not a second execution path.

        Caller must use the existing Core/Worker acceptance boundary first.
        The durable record contains the actual accepted scalar observation.
        """
        from .worker import Receipt
        from .capability import EffectKind
        if not isinstance(receipt, Receipt):
            raise ValueError("accepted Core receipt required")
        if receipt.authorization.capability.effect_kind is not EffectKind.READ_ONLY:
            raise GoalConflict("effect_intent_required")
        auth = receipt.authorization
        request = auth.request
        self._scope(request, origin)
        require_identifier(conversation_id, "conversation id")
        if (auth.scope.owner_id, auth.scope.profile_id, auth.scope.session_id) != (
                request.owner_id, request.profile_id, request.session_id):
            raise ValueError("receipt scope mismatch")
        if receipt.observed is None or not auth.capability.result_kind.accepts(receipt.observed):
            raise ValueError("invalid receipt observation")
        if not receipt.verified_observation() or type(receipt.observed) not in (str, int, float, bool):
            raise ValueError("non-scalar result requires later artifact evidence")
        ref = ContextReference("core_receipt", request.request_id)
        state = GoalState(GoalIdentity(uuid4().hex, self._owner_id, self._profile_id),
                          conversation_id, request.request_id, auth.capability.capability_id,
                          TaskShape.DIRECT, lifecycle=GoalLifecycle.SUCCEEDED,
                          steps=(GoalStep(uuid4().hex, GoalLifecycle.SUCCEEDED, (ref,)),),
                          result_reference=ref, evidence=(ref,), result_value=receipt.observed)
        with self._transaction(write=True) as db:
            self._insert(db, state, request.request_id)
            trace = Correlation.from_request(request, goal=state.identity,
                plan_version=state.plan_version, step_id=state.steps[0].step_id,
                attempt_id=request.request_id)
            self._start_record(db, trace, auth.capability.capability_id)
            self._finish_record(db, trace, auth.capability.capability_id,
                                AttemptStatus.ACCEPTED, observed=receipt.observed)
        return state


def describe_resolution(resolution: GoalResolution) -> str:
    """Render only the Core result, never a second Brain decision or effect."""
    if resolution.feedback is not None:
        feedback = resolution.feedback
        messages = {
            "goal_selection_required": "Hangi hedefi kastediyorsun?",
            "unobserved_goal": "Bu hedef mevcut bağlamda doğrulanmadı. Hedefi netleştirir misin?",
            "stale_goal": "Hedef bu sırada değişti. Güncel durumunu kontrol edip tekrar belirtir misin?",
            "terminal_goal": "Bu hedef kapanmış; yeniden etkinleştirilmedi.",
            "invalid_pause": "Bu hedef mevcut durumunda duraklatılamıyor.",
            "invalid_resume": "Bu hedef duraklatılmış değil.",
            "paused_goal_requires_resume": "Hedef duraklatılmış; sürdürme talimatı gerekiyor.",
            "duplicate_request": "Bu istek daha önce işlendi; tekrar uygulanmadı.",
            "invalid_goal_relation": "Hedefle ilişkisi net değil. Hangi hedef ve işlem?",
            "unknown_goal": "Hedef kaydı bulunamadı.",
        }
        if feedback.reason == "missing_data":
            return "İşlem yapılmadı. Eksik bilgi: " + ", ".join(feedback.missing_fields)
        return messages.get(feedback.reason, "Hedef değişmedi; gerekli bilgi: " +
                            ", ".join(feedback.missing_fields))
    if resolution.state is None:
        raise ValueError("not a goal resolution")
    state = resolution.state
    labels = {
        GoalLifecycle.CREATED: "kayıtlı, yürütme henüz başlamadı",
        GoalLifecycle.RUNNING: "çalışıyor",
        GoalLifecycle.WAITING: "bekliyor",
        GoalLifecycle.PAUSED: "duraklatıldı",
        GoalLifecycle.CANCELLED: "iptal edildi",
        GoalLifecycle.SUCCEEDED: "kanıtla tamamlandı",
        GoalLifecycle.PARTIAL: "kısmi sonuç",
        GoalLifecycle.FAILED: "başarısız",
        GoalLifecycle.UNKNOWN: "sonuç bilinmiyor",
    }
    summary = f"Hedef {state.identity.goal_id}: {labels[state.lifecycle]} (sürüm {state.version})."
    if state.steps:
        counts = tuple((label, sum(step.lifecycle is lifecycle for step in state.steps))
                       for lifecycle, label in (
                           (GoalLifecycle.SUCCEEDED, "kanıtlı"),
                           (GoalLifecycle.PARTIAL, "kısmi"),
                           (GoalLifecycle.FAILED, "başarısız"),
                           (GoalLifecycle.UNKNOWN, "belirsiz"),
                           (GoalLifecycle.RUNNING, "çalışan"),
                           (GoalLifecycle.CREATED, "başlamamış"),
                           (GoalLifecycle.WAITING, "bekleyen"),
                           (GoalLifecycle.PAUSED, "duraklatılan"),
                           (GoalLifecycle.CANCELLED, "iptal edilen")))
        summary += " Adımlar: " + ", ".join(f"{count} {label}" for label, count in counts if count) + "."
        if any(step.lifecycle is GoalLifecycle.UNKNOWN for step in state.steps):
            summary += " Belirsiz adım başarı sayılmadı; uzlaştırma olmadan tekrarlanmaz."
    if state.current_plan is not None and state.lifecycle not in TERMINAL:
        summary += " " + describe_plan(state.current_plan)
    return summary
