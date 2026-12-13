"""Stage 08: Core's single persistent goal authority.

Brain proposes a relation and selects a versioned, observed reference. Core alone
reduces state. No scheduling, external effects, language routing or Memory writes.
"""

from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
import json
from math import isfinite
import sqlite3
from uuid import uuid4

from .decision import BrainDecision, DecisionKind, GoalRelation, TaskShape
from .paths import ProfilePaths
from .planning import PlanProposal, describe_plan, reusable_step_candidates, validate_catalog
from .request import (ContextReference, Request, RequestOrigin, require_identifier,
                      require_text, require_references)
from .runtime import Correlation, GoalIdentity, GoalLifecycle, Progress
from .wire import decode_plan_record

GOAL_REFERENCE = "goal"
TERMINAL = frozenset({GoalLifecycle.SUCCEEDED, GoalLifecycle.PARTIAL,
                      GoalLifecycle.FAILED, GoalLifecycle.CANCELLED, GoalLifecycle.UNKNOWN})
RUNNABLE = frozenset({GoalLifecycle.CREATED, GoalLifecycle.RUNNING})
_SCHEMA = 1
_APPLICATION = 0x4A563347
MAX_CARDS = 24


class GoalConflict(ValueError):
    """A stale version, duplicate request or terminal/invalid transition."""


class GoalStorageError(ValueError):
    """The store cannot be trusted; do not reset or reconstruct it silently."""


@dataclass(frozen=True, slots=True)
class GoalStep:
    step_id: str
    lifecycle: GoalLifecycle
    evidence: tuple[ContextReference, ...] = field(default=(), repr=False)
    observed: str | int | float | bool | None = field(default=None, repr=False)

    def __post_init__(self):
        require_identifier(self.step_id, "step id")
        if not isinstance(self.lifecycle, GoalLifecycle):
            raise ValueError("invalid step lifecycle")
        require_references(self.evidence)
        if self.lifecycle in (GoalLifecycle.SUCCEEDED, GoalLifecycle.PARTIAL) and not self.evidence:
            raise ValueError("completed step requires evidence")
        if type(self.observed) not in (str, int, float, bool, type(None)):
            raise ValueError("invalid step observation")
        if type(self.observed) is float and not isfinite(self.observed):
            raise ValueError("invalid step observation")
        if self.observed is not None and self.lifecycle is not GoalLifecycle.SUCCEEDED:
            raise ValueError("unaccepted step observation")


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
            if any(s.lifecycle is GoalLifecycle.SUCCEEDED and s.observed is None for s in self.steps):
                raise ValueError("completed plan step requires accepted observation")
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
        if any(type(s) is not dict or set(s) not in (
                {"step_id", "lifecycle", "evidence"},
                {"step_id", "lifecycle", "evidence", "observed"}) for s in data["steps"]):
            raise ValueError("invalid stored step fields")
        data["steps"] = tuple(GoalStep(step_id=s["step_id"],
                                lifecycle=GoalLifecycle(s["lifecycle"]),
                                evidence=references(s["evidence"]), observed=s.get("observed"))
                              for s in data["steps"])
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
    return replace(state, lifecycle=next_state, intent=new_intent,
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
                fresh = db.execute("PRAGMA user_version").fetchone()[0] == 0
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
                        db.execute(f"PRAGMA application_id = {_APPLICATION}")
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

    def _check_install_snapshot(self, db, old, proposal, request, conversation_id):
        if (old.conversation_id != conversation_id or proposal.shape is not old.task_shape
                or not proposal.matches_snapshot(old.identity, old.version, old.plan_version,
                                                 old.lifecycle, request)):
            raise GoalConflict("stale_or_wrong_plan")
        linked = db.execute("SELECT goal_id FROM mutations WHERE request_id=?",
                            (request.request_id,)).fetchone()
        if (linked != (old.identity.goal_id,)
                or request.request_id != (old.last_request_id or old.original_request_id)
                or (old.plan is not None and old.plan.request_id == request.request_id)):
            raise GoalConflict("plan_request_not_linked")

    def _revalidate_observations(self, old, proposal, request, origin, catalog, workers):
        """Only registered domain verifiers may preserve an observation.

        Verify dependency closure in order, using the same current Core
        authorization and catalog. No model verdict, caller-supplied success
        ids, worker execution or database transaction can stand in for evidence.
        """
        from .capability import EffectKind
        from .core import Authorization, TrustedScope, _authorize_action
        from .request import check_references
        from .worker import ObservationVerifier, Worker
        if old.plan is None or workers is None:
            return ()
        if not callable(getattr(workers, "get", None)):
            raise ValueError("registered workers required")
        accepted = {step.step_id: step for step in old.steps
                    if step.lifecycle is GoalLifecycle.SUCCEEDED and step.evidence
                    and step.observed is not None}
        candidates = reusable_step_candidates(old.plan, proposal, tuple(accepted))
        steps = {step.step_id: step for step in proposal.steps}
        verified = {}
        scope = TrustedScope(request.profile_id, request.session_id, request.owner_id)
        for key in candidates:
            step = steps[key]
            if (any(dep not in verified for dep in step.dependencies)
                    or (proposal.shape is TaskShape.BATCH and
                        len(verified) != candidates.index(key))):
                continue
            worker = workers.get(step.action.capability_id)
            if not isinstance(worker, Worker) or not isinstance(worker, ObservationVerifier):
                continue
            try:
                action = step.bind_action(verified)
                check_references(tuple(arg.value for arg in action.arguments
                                       if isinstance(arg.value, ContextReference)),
                                 tuple(ref for ref in origin.available_references
                                       if ref.kind != GOAL_REFERENCE))
                verdict = _authorize_action(request, action, catalog, scope)
                prior = accepted[key]
                if (not isinstance(verdict, Authorization)
                        or verdict.capability.effect_kind is not EffectKind.READ_ONLY
                        or not verdict.capability.result_kind.accepts(prior.observed)):
                    continue
                valid = worker.verify_observation(verdict, prior.observed, prior.evidence)
            except Exception:
                # A missing, stale or unavailable domain observation is not evidence.
                continue
            if valid is True:
                verified[key] = prior.observed
        return tuple(verified)

    def install_plan(self, proposal: PlanProposal, request: Request, conversation_id: str,
                     *, origin: RequestOrigin, catalog, expected_expert_id=None,
                     expected_domain_id=None, workers=None):
        """Install through the same GoalState CAS; never execute plan steps here."""
        self._scope(request, origin)
        require_identifier(conversation_id, "conversation id")
        if not isinstance(proposal, PlanProposal):
            raise ValueError("invalid plan installation")
        validate_catalog(proposal, catalog.hub, available_references=origin.available_references,
                         expected_expert_id=expected_expert_id, expected_domain_id=expected_domain_id)
        # Verify the trusted current snapshot before calling domain code. Do not
        # hold a write lock over file/device verification.
        with self._transaction() as db:
            snapshot = self._read(db, proposal.goal.goal_id)
            self._check_install_snapshot(db, snapshot, proposal, request, conversation_id)
        keep = self._revalidate_observations(snapshot, proposal, request, origin, catalog, workers)
        with self._transaction(write=True) as db:
            old = self._read(db, proposal.goal.goal_id)
            self._check_install_snapshot(db, old, proposal, request, conversation_id)
            if old != snapshot:
                raise GoalConflict("stale_goal")
            accepted = {step.step_id: step for step in old.steps
                        if step.lifecycle is GoalLifecycle.SUCCEEDED and step.evidence}
            if old.plan is not None:
                # Until effect reconciliation exists, don't lose uncertain execution
                # state or allow completed effectful work to be blindly repeated.
                from .capability import EffectKind
                previous = {step.step_id: step for step in old.plan.steps}
                for step in old.steps:
                    if step.lifecycle is GoalLifecycle.CREATED or step.step_id in keep:
                        continue
                    if (step.lifecycle is not GoalLifecycle.SUCCEEDED
                            or catalog.hub.get(previous[step.step_id].action.capability_id).effect_kind
                               is not EffectKind.READ_ONLY):
                        raise GoalConflict("plan_revision_requires_reconciliation")
            elif old.steps:
                raise GoalConflict("unbound_plan_evidence")
            steps = tuple(accepted[step.step_id] if step.step_id in keep else
                          GoalStep(step.step_id, GoalLifecycle.CREATED)
                          for step in proposal.steps)
            new = replace(old, version=old.version + 1, plan_version=old.plan_version + 1,
                          plan=proposal, steps=steps)
            self._write_state(db, old, new)
            return new

    def _check_plan_correlation(self, state, correlation, conversation_id, request):
        if (not isinstance(correlation, Correlation) or correlation.goal is None
                or correlation.step_id is None or correlation.attempt_id is None
                or (correlation.request_id, correlation.session_id,
                    correlation.owner_id, correlation.profile_id) !=
                   (request.request_id, request.session_id, request.owner_id, request.profile_id)):
            raise GoalConflict("invalid_plan_correlation")
        if (state.conversation_id != conversation_id or state.identity != correlation.goal
                or state.lifecycle not in RUNNABLE
                or request.request_id != (state.last_request_id or state.original_request_id)
                or state.current_plan is None or state.plan_version != correlation.plan_version
                or not any(step.step_id == correlation.step_id for step in state.steps)):
            raise GoalConflict("stale_or_inactive_plan")
        return state

    def assert_plan_current(self, correlation: Correlation, conversation_id: str,
                            request: Request, *, origin: RequestOrigin):
        """Live goal/plan fence only; stage 10 owns attempt/lease/start validation."""
        if not isinstance(correlation, Correlation) or correlation.goal is None:
            raise GoalConflict("invalid_plan_correlation")
        state = self.read(correlation.goal.goal_id, conversation_id, request, origin=origin)
        return self._check_plan_correlation(state, correlation, conversation_id, request)

    def _bound_plan_action(self, state, correlation, origin):
        """Resolve one selected step, not choose, schedule or start one."""
        from .decision import TaskShape
        from .request import check_references
        plan = state.current_plan
        index = next(i for i, step in enumerate(plan.steps) if step.step_id == correlation.step_id)
        step = plan.steps[index]
        progress = {item.step_id: item for item in state.steps}
        if progress[step.step_id].lifecycle is not GoalLifecycle.CREATED:
            raise GoalConflict("plan_step_not_pending")
        dependencies = (tuple(item.step_id for item in plan.steps[:index])
                        if plan.shape is TaskShape.BATCH else step.dependencies)
        if any(progress[key].lifecycle is not GoalLifecycle.SUCCEEDED
               or progress[key].observed is None for key in dependencies):
            raise GoalConflict("plan_dependencies_incomplete")
        action = step.bind_action({key: progress[key].observed for key in dependencies})
        # Control references are never domain resource arguments.
        check_references(tuple(arg.value for arg in action.arguments
                               if isinstance(arg.value, ContextReference)),
                         tuple(ref for ref in origin.available_references if ref.kind != GOAL_REFERENCE))
        return action

    def authorize_plan_step(self, correlation: Correlation, request: Request, conversation_id: str,
                            *, origin: RequestOrigin, catalog):
        """Bind the selected step to the one existing authorization boundary.

        Stage 09 exercises actual read-only observations. Effectful execution,
        attempt leases and restart reconciliation remain 10/11 responsibilities.
        """
        from .capability import EffectKind
        from .core import Authorization, TrustedScope, _authorize_action
        state = self.assert_plan_current(correlation, conversation_id, request, origin=origin)
        action = self._bound_plan_action(state, correlation, origin)
        if catalog.hub.get(action.capability_id).effect_kind is not EffectKind.READ_ONLY:
            raise GoalConflict("plan_effect_not_yet_supported")
        scope = TrustedScope(request.profile_id, request.session_id, request.owner_id)
        verdict = _authorize_action(request, action, catalog, scope)
        return replace(verdict, correlation=correlation) if isinstance(verdict, Authorization) else verdict

    def _validate_plan_authorization(self, state, auth, conversation_id, origin, catalog):
        from .capability import EffectKind
        from .core import Authorization, Risk, TrustedScope, _authorize_action
        if not isinstance(auth, Authorization) or auth.correlation is None:
            raise GoalConflict("plan_authorization_required")
        request = auth.request
        self._scope(request, origin)
        self._check_plan_correlation(state, auth.correlation, conversation_id, request)
        action = self._bound_plan_action(state, auth.correlation, origin)
        capability = catalog.hub.validate(action)
        if (auth.scope != TrustedScope(request.profile_id, request.session_id, request.owner_id)
                or auth.risk is not Risk.READ or capability.effect_kind is not EffectKind.READ_ONLY
                or auth.capability != capability or auth.proposal.capability_id != action.capability_id
                or not action.matches_arguments(auth.proposal.arguments)):
            raise GoalConflict("plan_authorization_mismatch")
        # The same shared Core check still applies to the fresh bound action.
        # A dataclass carrying the right correlation is not sufficient authority.
        verdict = _authorize_action(request, action, catalog, auth.scope)
        if not isinstance(verdict, Authorization) or replace(verdict, correlation=auth.correlation) != auth:
            raise GoalConflict("plan_authorization_mismatch")

    def revalidate_plan_authorization(self, auth, conversation_id, *, origin: RequestOrigin, catalog):
        """Called at the existing Worker boundary; no extra authority is granted."""
        from .core import Authorization
        if not isinstance(auth, Authorization) or auth.correlation is None or auth.correlation.goal is None:
            return False
        try:
            state = self.read(auth.correlation.goal.goal_id, conversation_id, auth.request, origin=origin)
            self._validate_plan_authorization(state, auth, conversation_id, origin, catalog)
        except ValueError:
            return False
        return True

    def record_plan_receipt(self, receipt, conversation_id, *, origin: RequestOrigin, catalog):
        """Persist one accepted observation in the existing state using a live CAS.

        The shared Worker produced the receipt. This accepts only scalar read-only
        observations; no global success, delivery, retry or external effect is inferred.
        """
        from .worker import Receipt
        if not isinstance(receipt, Receipt) or receipt.authorization.correlation is None:
            raise GoalConflict("plan_receipt_required")
        auth = receipt.authorization
        self._scope(auth.request, origin)
        require_identifier(conversation_id, "conversation id")
        correlation = auth.correlation
        if correlation.goal is None:
            raise GoalConflict("plan_receipt_required")
        if (type(receipt.observed) not in (str, int, float, bool)
                or not auth.capability.result_kind.accepts(receipt.observed)):
            raise GoalConflict("plan_receipt_observation_invalid")
        with self._transaction(write=True) as db:
            old = self._read(db, correlation.goal.goal_id)
            self._validate_plan_authorization(old, auth, conversation_id, origin, catalog)
            ref = ContextReference("core_receipt", ":".join((old.identity.goal_id,
                                   str(old.plan_version), correlation.step_id, correlation.attempt_id)))
            steps = tuple(replace(step, lifecycle=GoalLifecycle.SUCCEEDED,
                                  evidence=(ref,), observed=receipt.observed)
                          if step.step_id == correlation.step_id else step for step in old.steps)
            new = replace(old, version=old.version + 1, steps=steps, lifecycle=GoalLifecycle.RUNNING)
            self._write_state(db, old, new)
            return new

    def record_direct(self, receipt, conversation_id, *, origin: RequestOrigin):
        """Record an accepted non-reflex short result, not a second execution path.

        Caller must use the existing Core/Worker acceptance boundary first.
        The durable record contains the actual accepted scalar observation.
        """
        from .worker import Receipt
        if not isinstance(receipt, Receipt):
            raise ValueError("accepted Core receipt required")
        auth = receipt.authorization
        if auth.correlation is not None:
            raise ValueError("planned receipt requires plan acceptance")
        request = auth.request
        self._scope(request, origin)
        require_identifier(conversation_id, "conversation id")
        if (auth.scope.owner_id, auth.scope.profile_id, auth.scope.session_id) != (
                request.owner_id, request.profile_id, request.session_id):
            raise ValueError("receipt scope mismatch")
        if receipt.observed is None or not auth.capability.result_kind.accepts(receipt.observed):
            raise ValueError("invalid receipt observation")
        if type(receipt.observed) not in (str, int, float, bool):
            raise ValueError("non-scalar result requires later artifact evidence")
        ref = ContextReference("core_receipt", request.request_id)
        state = GoalState(GoalIdentity(uuid4().hex, self._owner_id, self._profile_id),
                          conversation_id, request.request_id, auth.capability.capability_id,
                          TaskShape.DIRECT, lifecycle=GoalLifecycle.SUCCEEDED,
                          steps=(GoalStep(uuid4().hex, GoalLifecycle.SUCCEEDED, (ref,)),),
                          result_reference=ref, evidence=(ref,), result_value=receipt.observed)
        with self._transaction(write=True) as db:
            self._insert(db, state, request.request_id)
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
    if state.current_plan is not None and state.lifecycle not in TERMINAL:
        summary += " " + describe_plan(state.current_plan)
    return summary
