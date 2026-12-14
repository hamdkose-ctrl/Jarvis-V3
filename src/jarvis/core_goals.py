"""Stage 08: Core's single persistent goal authority.

Brain proposes a relation and selects a versioned, observed reference. Core alone
reduces state. No scheduling, external effects, language routing or Memory writes.
"""

from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from heapq import nlargest
import json
import re
import sqlite3
import unicodedata
from uuid import uuid4

from .capability import EffectKind
from .core import Authorization, Receipt, Refusal, Refused, Risk, TrustedScope, authorize
from .decision import (BrainDecision, ContractValue, DecisionKind, ExpertProposal, GoalRelation,
                       TaskShape, require_value)
from .paths import ProfilePaths
from .planning import PlanProposal, describe_plan, reusable_step_candidates, validate_catalog
from .request import (ContextReference, Request, RequestOrigin, RequestSource, require_identifier,
                      check_references, require_text, require_references)
from .runtime import Correlation, EffectState, GoalIdentity, GoalLifecycle, Progress, ResultStatus
from .wire import decode_plan_record

GOAL_REFERENCE = "goal"
GOAL_QUESTION_REFERENCE = "goal_question"
CONTROL_REFERENCES = frozenset({GOAL_REFERENCE, GOAL_QUESTION_REFERENCE})
TERMINAL = frozenset({GoalLifecycle.SUCCEEDED, GoalLifecycle.PARTIAL,
                      GoalLifecycle.FAILED, GoalLifecycle.CANCELLED, GoalLifecycle.UNKNOWN})
RUNNABLE = frozenset({GoalLifecycle.CREATED, GoalLifecycle.RUNNING})
_SCHEMA = 4
_PRE_PLAN_SCHEMA = 3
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
    attempt_id: str | None = None
    observed: str | int | float | bool | None = field(default=None, repr=False)
    local_effect: bool = False

    def __post_init__(self):
        require_identifier(self.step_id, "step id")
        if not isinstance(self.lifecycle, GoalLifecycle):
            raise ValueError("invalid step lifecycle")
        require_references(self.evidence)
        if type(self.local_effect) is not bool:
            raise ValueError("invalid effect marker")
        if self.attempt_id is not None:
            require_identifier(self.attempt_id, "step attempt id")
        if self.lifecycle is GoalLifecycle.RUNNING and self.attempt_id is None:
            raise ValueError("running step requires attempt")
        if self.lifecycle is not GoalLifecycle.RUNNING and self.attempt_id is not None:
            raise ValueError("attempt requires running step")
        if self.lifecycle in (GoalLifecycle.SUCCEEDED, GoalLifecycle.PARTIAL) and not self.evidence:
            raise ValueError("completed step requires evidence")
        require_value(self.observed)
        if isinstance(self.observed, ContextReference):
            raise ValueError("planned artifact observations are not supported yet")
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
    result_value: ContractValue = field(default=None, repr=False)
    source_references: tuple[ContextReference, ...] = field(default=(), repr=False)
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
        require_value(self.result_value)
        require_references(self.source_references)
        if any(ref.kind in CONTROL_REFERENCES for ref in self.source_references):
            raise ValueError("goal control reference is not a resource")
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
class GoalQuestion:
    """Pending target clarification; never an instruction or execution permit."""
    conversation_id: str
    request_id: str
    relation: GoalRelation
    intent: str = field(repr=False)
    source_references: tuple[ContextReference, ...] = field(default=(), repr=False)
    candidate_references: tuple[ContextReference, ...] = field(default=(), repr=False)

    def __post_init__(self):
        require_identifier(self.conversation_id, "conversation id")
        require_identifier(self.request_id, "question request id")
        if not isinstance(self.relation, GoalRelation) or self.relation is GoalRelation.NEW:
            raise ValueError("invalid goal question relation")
        require_text(self.intent, "question intent")
        require_references(self.source_references)
        if any(ref.kind in CONTROL_REFERENCES for ref in self.source_references):
            raise ValueError("invalid question sources")
        require_references(self.candidate_references)
        if (any(ref.kind != GOAL_REFERENCE for ref in self.candidate_references)
                or len(set(self.candidate_references)) != len(self.candidate_references)):
            raise ValueError("invalid question candidates")

    @property
    def reference(self):
        return ContextReference(GOAL_QUESTION_REFERENCE, self.request_id)


@dataclass(frozen=True, slots=True)
class GoalObservation:
    """Local, request-bound version view; only the bounded cards and questions reach Brain."""

    request: Request = field(repr=False)
    conversation_id: str
    cards: tuple[GoalCard, ...] = field(default=(), repr=False)
    more: bool = False
    questions: tuple[GoalQuestion, ...] = field(default=(), repr=False)
    versions: tuple[tuple[ContextReference, GoalLifecycle], ...] = field(default=(), repr=False)


@dataclass(frozen=True, slots=True)
class GoalResolution:
    """Exactly one of state or feedback; neither means normal non-goal flow."""
    state: GoalState | None = None
    feedback: BrainFeedback | None = None
    source_answered_by: str | None = None

    def __post_init__(self):
        if self.state is not None and self.feedback is not None:
            raise ValueError("conflicting goal resolution")
        if self.source_answered_by is not None:
            require_identifier(self.source_answered_by, "source answer request")
            if self.state is None:
                raise ValueError("source answer requires committed state")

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
        if type(data) is not dict or set(data) not in (expected, expected - {"plan", "last_request_id"}):
            raise ValueError("invalid state schema")
        data["plan"] = None if data.get("plan") is None else decode_plan_record(data["plan"])
        data.setdefault("last_request_id", None)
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
               or not set(s) <= {"step_id", "lifecycle", "evidence", "attempt_id", "observed", "local_effect"}
               for s in data["steps"]):
            raise ValueError("invalid stored step fields")
        data["steps"] = tuple(GoalStep(step_id=s["step_id"],
                                lifecycle=GoalLifecycle(s["lifecycle"]),
                                evidence=references(s["evidence"]), attempt_id=s.get("attempt_id"),
                                observed=s.get("observed"), local_effect=s.get("local_effect", False))
                              for s in data["steps"])
        data["evidence"] = references(data["evidence"])
        data["source_references"] = references(data["source_references"])
        if type(data["result_value"]) is dict:
            data["result_value"] = ContextReference(**data["result_value"])
        if data["result_reference"] is not None:
            data["result_reference"] = ContextReference(**data["result_reference"])
        return GoalState(**data)
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError, RecursionError):
        raise GoalStorageError("invalid persisted goal") from None


def _lifecycle_problem(lifecycle: GoalLifecycle, relation: GoalRelation) -> str | None:
    if lifecycle in TERMINAL:
        return "terminal_goal"
    if relation is GoalRelation.PAUSE and lifecycle not in (
            GoalLifecycle.CREATED, GoalLifecycle.RUNNING, GoalLifecycle.WAITING):
        return "invalid_pause"
    if relation is GoalRelation.RESUME and lifecycle is not GoalLifecycle.PAUSED:
        return "invalid_resume"
    if relation is GoalRelation.CONTINUE and lifecycle is GoalLifecycle.PAUSED:
        return "paused_goal_requires_resume"
    return None


def _goal_terms(text: str) -> frozenset[str]:
    normalized = unicodedata.normalize("NFKC", text).casefold().replace("\u0307", "")
    return frozenset(re.findall(r"[^\W_]+", normalized))


def _reduce(state: GoalState, relation: GoalRelation, intent: str, sources=()) -> GoalState:
    """Pure lifecycle reducer. A plan revision invalidates every older proposal."""
    if problem := _lifecycle_problem(state.lifecycle, relation):
        raise GoalConflict(problem)
    next_state = state.lifecycle
    plan_version = state.plan_version
    new_intent = state.intent
    source_refs = state.source_references
    if relation is GoalRelation.PAUSE:
        next_state = GoalLifecycle.PAUSED
    elif relation is GoalRelation.RESUME:
        next_state = GoalLifecycle.CREATED
    elif relation is GoalRelation.CANCEL:
        next_state = GoalLifecycle.CANCELLED
    elif relation in (GoalRelation.ADD, GoalRelation.CHANGE):
        # 09 owns plan construction. Preserve existing evidence; don't invent steps.
        new_intent = state.intent + "\n" + intent if relation is GoalRelation.ADD else intent
        plan_version += 1
        if sources:
            source_refs = tuple(dict.fromkeys(source_refs + sources)) if relation is GoalRelation.ADD else sources
    elif relation is GoalRelation.CONTINUE:
        combined = tuple(dict.fromkeys(source_refs + sources))
        if combined != source_refs:
            source_refs = combined
            plan_version += 1
    else:
        raise GoalConflict("invalid_relation")
    # Revoke attempt identity on pause/revision; the reservation remains
    # occupied until actual physical exit. Reads can resume; an interrupted
    # local mutation is uncertain and cannot be blindly repeated.
    steps = state.steps
    if relation in (GoalRelation.PAUSE, GoalRelation.CANCEL, GoalRelation.ADD, GoalRelation.CHANGE):
        target = GoalLifecycle.CANCELLED if relation is GoalRelation.CANCEL else GoalLifecycle.CREATED
        steps = tuple(replace(step, lifecycle=GoalLifecycle.UNKNOWN if step.local_effect else target,
                              attempt_id=None)
                      if step.lifecycle is GoalLifecycle.RUNNING else step for step in steps)
        # An interrupted local mutation may already have happened; do not
        # describe it as cancelled or allow a blind replacement plan.
        if any(s.lifecycle is GoalLifecycle.UNKNOWN and s.local_effect for s in steps):
            next_state = GoalLifecycle.UNKNOWN
    return replace(state, lifecycle=next_state, intent=new_intent, steps=steps,
                   version=state.version + 1, plan_version=plan_version,
                   source_references=source_refs)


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
                        db.execute("""CREATE TABLE goal_questions(
                            request_id TEXT PRIMARY KEY, conversation TEXT NOT NULL,
                            relation TEXT NOT NULL, intent TEXT NOT NULL, sources TEXT NOT NULL,
                            candidates TEXT NOT NULL,
                            answered_by TEXT REFERENCES mutations(request_id))""")
                        db.execute("CREATE INDEX question_conversation ON goal_questions(conversation, answered_by)")
                        db.execute("""CREATE TABLE source_answers(
                            conversation TEXT NOT NULL, question_id TEXT NOT NULL,
                            answered_by TEXT NOT NULL REFERENCES mutations(request_id),
                            PRIMARY KEY(conversation, question_id))""")
                        db.execute(f"PRAGMA application_id = {_APPLICATION}")
                        db.execute(f"PRAGMA user_version = {_SCHEMA}")
                    elif version not in (_PRE_PLAN_SCHEMA, _SCHEMA) or app != _APPLICATION:
                        raise GoalStorageError("unsupported goal database")
                    if db.execute("SELECT owner, profile FROM scope").fetchall() != [
                            (self._owner_id, self._profile_id)]:
                        raise GoalStorageError("goal database scope mismatch")
                    if write and version == _PRE_PLAN_SCHEMA:
                        # The tables are unchanged. Existing v3 rows keep their exact evidence.
                        db.execute(f"PRAGMA user_version = {_SCHEMA}")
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

    def _no_duplicate(self, db, request_id, *, allow_question=False):
        if (db.execute("SELECT 1 FROM mutations WHERE request_id=?", (request_id,)).fetchone()
                or (not allow_question and db.execute(
                    "SELECT 1 FROM goal_questions WHERE request_id=?", (request_id,)).fetchone())):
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

    def card_page(self, conversation_id, request: Request, *, origin: RequestOrigin, offset=0):
        """Bounded typed paging. Open goals first; order is never a target selection."""
        return self._load_cards(conversation_id, request, origin, offset=offset, find_related=False)

    def relevant_cards(self, conversation_id, request: Request, *, origin: RequestOrigin):
        """Surface possible targets from the entire conversation, never decide meaning."""
        return self._load_cards(conversation_id, request, origin, find_related=True)

    def _load_cards(self, conversation_id, request, origin, *, offset=0, find_related=False):
        self._scope(request, origin)
        require_identifier(conversation_id, "conversation id")
        if type(offset) is not int or offset < 0:
            raise ValueError("invalid goal page offset")
        if not self._path.exists():
            return (), False
        with self._transaction() as db:
            if find_related:
                cards, more, _ = self._read_related_view(db, conversation_id, request)
                return cards, more
            return self._read_cards(db, conversation_id, request, offset=offset)

    def observe(self, conversation_id, request: Request, *, origin: RequestOrigin) -> GoalObservation:
        self._scope(request, origin)
        require_identifier(conversation_id, "conversation id")
        if not self._path.exists():
            return GoalObservation(request, conversation_id)
        with self._transaction() as db:
            cards, more, versions = self._read_related_view(db, conversation_id, request)
            questions = self._read_questions(db, conversation_id)
            return GoalObservation(request, conversation_id, cards, more, questions, versions)

    def _read_cards(self, db, conversation_id, request, *, offset=0):
        terminal = tuple(sorted(item.value for item in TERMINAL))
        terminal_order = "json_extract(state, '$.lifecycle') IN (" + ",".join("?" for _ in terminal) + ")"
        rows = db.execute(
            "SELECT id, conversation, version, state FROM goals WHERE conversation=? "
            f"ORDER BY {terminal_order}, id LIMIT ? OFFSET ?",
            (conversation_id, *terminal, MAX_CARDS + 1, offset)).fetchall()
        cards = tuple(self._row(row).card for row in rows[:MAX_CARDS])
        more = len(rows) > MAX_CARDS

        # A trusted typed selection can name a card outside the current page.
        selected = tuple(ref for ref in request.context if ref.kind == GOAL_REFERENCE)
        if len(selected) == 1:
            if any(card.reference == selected[0] for card in cards):
                return cards, more
            goal_id, separator, _ = selected[0].reference_id.partition(":")
            if separator:
                require_identifier(goal_id, "selected goal id")
                row = db.execute("SELECT id, conversation, version, state FROM goals "
                                 "WHERE id=? AND conversation=?", (goal_id, conversation_id)).fetchone()
                if row is not None:
                    card = self._row(row).card
                    if card.reference == selected[0]:
                        return (card,) + cards[:MAX_CARDS - 1], more or len(cards) == MAX_CARDS

        return cards, more

    def _read_related_view(self, db, conversation_id, request):
        # The same metadata scan supplies ranking and the pre-Brain version fence.
        # Fetch full states only for the final, bounded set of cards.
        metadata = {
            goal_id: (version, lifecycle, intent)
            for goal_id, version, lifecycle, intent in db.execute(
                "SELECT id, version, json_extract(state, '$.lifecycle'), "
                "json_extract(state, '$.intent') FROM goals WHERE conversation=? ORDER BY id",
                (conversation_id,))
        }
        terminal = {item.value for item in TERMINAL}
        open_ids, terminal_ids = [], []
        for goal_id, (_, lifecycle, _) in metadata.items():
            (terminal_ids if lifecycle in terminal else open_ids).append(goal_id)
        visible = (open_ids + terminal_ids)[:MAX_CARDS]
        more = len(metadata) > MAX_CARDS

        selected = tuple(ref for ref in request.context if ref.kind == GOAL_REFERENCE)
        selected_id = None
        if len(selected) == 1:
            goal_id, separator, version = selected[0].reference_id.partition(":")
            if separator:
                require_identifier(goal_id, "selected goal id")
                if goal_id in metadata and version == str(metadata[goal_id][0]):
                    selected_id = goal_id
                    if goal_id not in visible:
                        visible = [goal_id, *visible[:MAX_CARDS - 1]]

        if selected_id is None and more and (terms := _goal_terms(request.text or "")):
            # Literal retrieval only. Brain remains responsible for selecting a target.
            frequencies = Counter()
            matches = []
            for goal_id, (_, lifecycle, intent) in metadata.items():
                shared = terms & _goal_terms(intent) if isinstance(intent, str) else frozenset()
                exact_id = goal_id in terms
                if exact_id or shared:
                    frequencies.update(shared)
                    matches.append((goal_id, exact_id, shared, lifecycle not in terminal))

            def rank(item):
                _, exact_id, shared, open_goal = item
                return exact_id, tuple(sorted(-frequencies[term] for term in shared)), open_goal

            ranked = (item[0] for item in nlargest(MAX_CARDS, matches, key=rank))
            visible = list(dict.fromkeys((*ranked, *visible)))[:MAX_CARDS]

        cards = ()
        if visible:
            marks = ",".join("?" for _ in visible)
            rows = db.execute(
                "SELECT id, conversation, version, state FROM goals WHERE conversation=? "
                f"AND id IN ({marks})", (conversation_id, *visible))
            by_id = {row[0]: self._row(row).card for row in rows}
            cards = tuple(by_id[goal_id] for goal_id in visible)

        if not more:
            return cards, more, tuple((card.reference, card.lifecycle) for card in cards)
        versions = []
        for goal_id, (version, lifecycle, _) in metadata.items():
            try:
                lifecycle = GoalLifecycle(lifecycle)
                require_identifier(goal_id, "candidate goal id")
            except ValueError:
                raise GoalStorageError("invalid goal candidate") from None
            versions.append((ContextReference(GOAL_REFERENCE, f"{goal_id}:{version}"), lifecycle))
        return cards, more, tuple(versions)

    def cards(self, conversation_id, request: Request, *, origin: RequestOrigin, offset=0):
        return self.card_page(conversation_id, request, origin=origin, offset=offset)[0]

    def _question_row(self, row):
        try:
            question_id, conversation, relation, intent, sources, candidates = row
            decoded, targets = json.loads(sources), json.loads(candidates)
            if type(decoded) is not list or type(targets) is not list:
                raise ValueError("invalid question references")
            return GoalQuestion(conversation, question_id, GoalRelation(relation), intent,
                                tuple(ContextReference(**item) for item in decoded),
                                tuple(ContextReference(**item) for item in targets))
        except (TypeError, ValueError, KeyError, RecursionError):
            raise GoalStorageError("invalid persisted goal question") from None

    def questions(self, conversation_id, request: Request, *, origin: RequestOrigin):
        self._scope(request, origin)
        require_identifier(conversation_id, "conversation id")
        if not self._path.exists():
            return ()
        with self._transaction() as db:
            return self._read_questions(db, conversation_id)

    def _read_questions(self, db, conversation_id):
        rows = db.execute("SELECT request_id, conversation, relation, intent, sources, candidates "
                          "FROM goal_questions WHERE conversation=? AND answered_by IS NULL "
                          "ORDER BY rowid DESC LIMIT ?", (conversation_id, MAX_CARDS))
        return tuple(self._question_row(row) for row in rows)

    def _ask_target(self, request, conversation_id, relation, intent, sources, cards, versions):
        from dataclasses import asdict
        question = GoalQuestion(conversation_id, request.request_id, relation, intent, sources)
        with self._transaction(write=True) as db:
            self._no_duplicate(db, request.request_id, allow_question=True)
            row = db.execute("SELECT request_id, conversation, relation, intent, sources, candidates, answered_by "
                             "FROM goal_questions WHERE request_id=?", (question.request_id,)).fetchone()
            if row is not None:
                if (row[-1] is not None
                        or replace(self._question_row(row[:-1]), candidate_references=()) != question):
                    raise GoalConflict("duplicate_request")
                return self._feedback(request, "goal_selection_required")

            # Keep the versions observed before the Brain call, never read newer ones here.
            eligible = tuple(ref for ref, lifecycle in versions
                             if _lifecycle_problem(lifecycle, relation) is None)
            if not eligible:
                reasons = {
                    GoalRelation.CANCEL: "no_goal_to_cancel",
                    GoalRelation.PAUSE: "no_goal_to_pause",
                    GoalRelation.RESUME: "no_goal_to_resume",
                }
                return self._feedback(request, reasons.get(relation, "no_open_goal"))

            eligible_refs = set(eligible)
            visible = tuple(card.reference for card in cards if card.reference in eligible_refs)
            candidates = tuple(dict.fromkeys((*visible, *eligible)))
            db.execute("INSERT INTO goal_questions VALUES (?, ?, ?, ?, ?, ?, NULL)",
                       (question.request_id, conversation_id, relation.value, intent,
                        json.dumps([asdict(ref) for ref in sources], ensure_ascii=True),
                        json.dumps([asdict(ref) for ref in candidates], ensure_ascii=True)))
        return self._feedback(request, "goal_selection_required")

    def read(self, goal_id, conversation_id, request: Request, *, origin: RequestOrigin):
        self._scope(request, origin)
        require_identifier(goal_id, "goal id")
        require_identifier(conversation_id, "conversation id")
        if not self._path.exists():
            raise GoalConflict("unknown_goal")
        with self._transaction() as db:
            state = self._read(db, goal_id)
            if state.conversation_id != conversation_id:
                raise GoalConflict("goal_conversation_mismatch")
            return state

    def _feedback(self, request, reason, fields=("goal",)):
        return GoalResolution(feedback=BrainFeedback(request.request_id, reason, fields))

    def _source_answer(self, db, conversation_id, question_id):
        row = db.execute(
            "SELECT a.answered_by, m.goal_id FROM source_answers a "
            "JOIN mutations m ON a.answered_by=m.request_id "
            "WHERE a.conversation=? AND a.question_id=?",
            (conversation_id, question_id)).fetchone()
        if row is None:
            return None
        state = self._read(db, row[1])
        if state.conversation_id != conversation_id or state.original_request_id != row[0]:
            raise GoalStorageError("source answer scope mismatch")
        return GoalResolution(state=state, source_answered_by=row[0])

    def committed_source_answer(self, conversation_id, question_id, request, *, origin):
        """Read committed answer provenance before a recovered source question is shown."""
        self._scope(request, origin)
        require_identifier(conversation_id, "conversation id")
        require_identifier(question_id, "source question id")
        if not self._path.exists():
            return None
        with self._transaction() as db:
            return self._source_answer(db, conversation_id, question_id)

    def resolve(self, decision: BrainDecision, conversation_id, *, origin: RequestOrigin,
                cards: tuple[GoalCard, ...], source_selection_valid=True,
                source_question_id=None, observation: GoalObservation | None = None) -> GoalResolution:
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
        if observation is not None and (not isinstance(observation, GoalObservation)
                or (observation.request, observation.conversation_id, observation.cards)
                != (request, conversation_id, cards)):
            raise ValueError("goal observation scope mismatch")
        if type(source_selection_valid) is not bool:
            raise ValueError("invalid source selection verdict")
        if source_question_id is not None:
            require_identifier(source_question_id, "source question id")
            if source_question_id == request.request_id:
                raise ValueError("question cannot answer itself")
        if decision.kind is not DecisionKind.TASK:
            return GoalResolution()
        relation = decision.relation
        refs = tuple(ref for ref in decision.references if ref.kind == GOAL_REFERENCE)
        question_refs = tuple(ref for ref in decision.references if ref.kind == GOAL_QUESTION_REFERENCE)
        sources = tuple(dict.fromkeys(ref for ref in decision.references if ref.kind not in CONTROL_REFERENCES))
        explicit_sources = tuple(ref for ref in request.context if ref.kind not in CONTROL_REFERENCES)
        if any(ref not in origin.available_references for ref in sources + question_refs):
            return self._feedback(request, "unobserved_goal")
        if explicit_sources and not set(explicit_sources) <= set(sources):
            return self._feedback(request, "missing_data", ("reference",))
        selected_questions = tuple(ref for ref in request.context if ref.kind == GOAL_QUESTION_REFERENCE)
        if selected_questions and (len(selected_questions) != 1 or question_refs != selected_questions):
            return self._feedback(request, "goal_selection_required")
        selected = tuple(ref for ref in request.context if ref.kind == GOAL_REFERENCE)
        if selected and (len(selected) != 1 or refs != selected):
            return self._feedback(request, "goal_selection_required")
        if ("reference" in decision.missing_fields and not refs and not question_refs):
            return GoalResolution()  # 03 owns observed source clarification.
        if (not refs and not question_refs and (relation is GoalRelation.NEW or
                          (relation is GoalRelation.CONTINUE and sources and source_selection_valid))):
            if decision.task_shape is TaskShape.DIRECT or decision.task_shape is None:
                return GoalResolution()
            if decision.missing_fields:
                return self._feedback(request, "missing_data", decision.missing_fields)
            state = GoalState(GoalIdentity(uuid4().hex, self._owner_id, self._profile_id),
                              conversation_id, request.request_id, decision.intent, decision.task_shape,
                              source_references=sources)
            try:
                with self._transaction(write=True) as db:
                    if source_question_id is not None:
                        if relation is not GoalRelation.CONTINUE or not sources or not source_selection_valid:
                            raise GoalConflict("invalid_source_answer")
                        previous = self._source_answer(db, conversation_id, source_question_id)
                        if previous is not None:
                            return previous
                    self._insert(db, state, request.request_id)
                    if source_question_id is not None:
                        db.execute("INSERT INTO source_answers VALUES (?, ?, ?)",
                                   (conversation_id, source_question_id, request.request_id))
            except GoalConflict as error:
                return self._feedback(request, str(error))
            return GoalResolution(state=state, source_answered_by=(
                request.request_id if source_question_id is not None else None))
        if relation is GoalRelation.CONTINUE and not refs and not question_refs and (
                decision.references or "reference" in decision.missing_fields):
            # A prior source question is not automatically a goal question.
            return GoalResolution()
        if relation in (None, GoalRelation.NEW):
            if decision.missing_fields:
                return self._feedback(request, "missing_data", decision.missing_fields)
            return self._feedback(request, "invalid_goal_relation")
        if len(refs) != 1 and not question_refs and (
                not decision.missing_fields or decision.missing_fields == ("goal",)):
            try:
                versions = (observation.versions if observation is not None else
                            tuple((card.reference, card.lifecycle) for card in cards))
                return self._ask_target(request, conversation_id, relation, decision.intent,
                                        sources, cards, versions)
            except GoalConflict as error:
                return self._feedback(request, str(error))
        if decision.missing_fields:
            return self._feedback(request, "missing_data", decision.missing_fields)
        if len(refs) != 1 or len(question_refs) > 1:
            return self._feedback(request, "goal_selection_required")
        card = next((item for item in cards if item.reference == refs[0]), None)
        if card is None:
            return self._feedback(request, "unobserved_goal")
        return self._apply_card(request, card, relation, decision.intent, sources=sources,
                                question_id=question_refs[0].reference_id if question_refs else None)

    def _apply_card(self, request, card, relation, intent, *, sources=(), question_id=None):
        try:
            with self._transaction(write=True) as db:
                old = self._read(db, card.identity.goal_id)
                if old.card != card:
                    raise GoalConflict("stale_goal")
                if question_id is not None:
                    row = db.execute("SELECT request_id, conversation, relation, intent, sources, candidates "
                                     "FROM goal_questions WHERE request_id=? AND conversation=? "
                                     "AND answered_by IS NULL",
                                     (question_id, card.conversation_id)).fetchone()
                    if row is None:
                        raise GoalConflict("stale_question")
                    question = self._question_row(row)
                    if question.relation is not relation:
                        raise GoalConflict("question_relation_mismatch")
                    if card.reference not in question.candidate_references:
                        raise GoalConflict("question_candidate_changed")
                    intent = question.intent
                    sources = tuple(dict.fromkeys(question.source_references + sources))
                new = replace(_reduce(old, relation, intent, sources), last_request_id=request.request_id)
                self._cas(db, old, new, request.request_id)
                if question_id is not None:
                    db.execute("UPDATE goal_questions SET answered_by=? WHERE request_id=?",
                               (request.request_id, question_id))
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

    @staticmethod
    def _plan_scope(request, origin):
        return TrustedScope(request.profile_id, request.session_id, request.owner_id,
                            request.request_id, origin.available_references)

    def _plan_verdict(self, request, action, origin, catalog, *, allow_local_change=False):
        if (request.source not in (RequestSource.TEXT, RequestSource.VOICE, RequestSource.UI)
                or request.ui is not None and request.ui.action_id != action.capability_id):
            return Refused(Refusal.SCOPE_MISMATCH, "Plan adımı bu girişle eşleşmiyor.", action)
        capability = catalog.hub.get(action.capability_id)
        if capability.effect_kind is not EffectKind.READ_ONLY and not (
                capability.effect_kind is EffectKind.LOCAL_CHANGE and allow_local_change is True):
            raise GoalConflict("plan_effect_not_yet_supported")
        proposal = ExpertProposal(request, capability.expert_id, action)
        instruction = catalog.bind_input(request, action) if catalog.bind_input is not None else None
        return authorize(proposal, catalog, self._plan_scope(request, origin), instruction=instruction)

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
        from .worker import ObservationVerifier, Worker
        if old.plan is None or workers is None:
            return ()
        if not callable(getattr(workers, "get", None)):
            raise ValueError("registered workers required")
        accepted = {step.step_id: step for step in old.steps
                    if step.lifecycle is GoalLifecycle.SUCCEEDED and step.evidence
                    and step.observed is not None and not step.local_effect}
        candidates = reusable_step_candidates(old.plan, proposal, tuple(accepted))
        steps = {step.step_id: step for step in proposal.steps}
        verified = {}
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
                                       if ref.kind not in CONTROL_REFERENCES))
                verdict = self._plan_verdict(request, action, origin, catalog)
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
                previous = {step.step_id: step for step in old.plan.steps}
                for step in old.steps:
                    if step.lifecycle is GoalLifecycle.CREATED or step.step_id in keep:
                        continue
                    if (step.local_effect or step.lifecycle is not GoalLifecycle.SUCCEEDED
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
            if all(step.lifecycle is GoalLifecycle.SUCCEEDED for step in steps):
                new = self._aggregate_steps(new)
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
                or state.current_plan is None or request.request_id != state.current_plan.request_id
                or state.plan_version != correlation.plan_version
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

    def _bound_plan_action(self, state, correlation, origin, *, claimed=False):
        """Resolve one selected step, not choose, schedule or start one."""
        plan = state.current_plan
        index = next(i for i, step in enumerate(plan.steps) if step.step_id == correlation.step_id)
        step = plan.steps[index]
        progress = {item.step_id: item for item in state.steps}
        selected = progress[step.step_id]
        if claimed:
            if selected.lifecycle is not GoalLifecycle.RUNNING or selected.attempt_id != correlation.attempt_id:
                raise GoalConflict("stale_or_inactive_attempt")
        elif selected.lifecycle is not GoalLifecycle.CREATED:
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
                         tuple(ref for ref in origin.available_references if ref.kind not in CONTROL_REFERENCES))
        return action

    def authorize_plan_step(self, correlation: Correlation, request: Request, conversation_id: str,
                            *, origin: RequestOrigin, catalog, allow_local_change=False):
        """Bind the selected step to the one existing authorization boundary.

        Local changes require explicit trusted runtime opt-in and a guarded
        registered adapter. External changes and durable reconciliation remain excluded.
        """
        state = self.assert_plan_current(correlation, conversation_id, request, origin=origin)
        action = self._bound_plan_action(state, correlation, origin)
        # Opt-in permits consideration, never substitutes for independent domain input.
        verdict = self._plan_verdict(request, action, origin, catalog,
                                     allow_local_change=allow_local_change)
        return replace(verdict, correlation=correlation) if isinstance(verdict, Authorization) else verdict

    def _validate_plan_authorization(self, state, auth, conversation_id, origin, catalog, *, claimed=False):
        if not isinstance(auth, Authorization) or auth.correlation is None:
            raise GoalConflict("plan_authorization_required")
        request = auth.request
        self._scope(request, origin)
        self._check_plan_correlation(state, auth.correlation, conversation_id, request)
        action = self._bound_plan_action(state, auth.correlation, origin, claimed=claimed)
        # Dataclass equality alone treats distinct scalar types as equal.
        if not action.matches_arguments(auth.proposal.arguments):
            raise GoalConflict("plan_authorization_mismatch")
        # Recompute the canonical verdict for the fresh bound action; correlation
        # alone cannot authorize a call, and the common Core validates it once.
        verdict = self._plan_verdict(request, action, origin, catalog,
                                     allow_local_change=auth.risk is Risk.LOCAL_CHANGE)
        if not isinstance(verdict, Authorization) or replace(verdict, correlation=auth.correlation) != auth:
            raise GoalConflict("plan_authorization_mismatch")

    def claim_step(self, candidate, lease, book, authorization, conversation_id, *,
                        origin: RequestOrigin, catalog):
        """Atomic claim in the single Core CAS; external mutations excluded."""
        from .core import Authorization, Risk
        from .scheduler import candidate_current, Lease, ReadyCandidate, ReservationBook
        if (not isinstance(candidate, ReadyCandidate) or not isinstance(lease, Lease)
                or not isinstance(book, ReservationBook)
                or not isinstance(authorization, Authorization)):
            raise GoalConflict("invalid_step_claim")
        request = authorization.request
        self._scope(request, origin)
        require_identifier(conversation_id, "conversation id")
        trace = lease.correlation
        if authorization.correlation != trace or trace != Correlation.from_request(
                request, goal=candidate.goal, plan_version=candidate.plan_version,
                step_id=candidate.step_id, attempt_id=trace.attempt_id):
            raise GoalConflict("step_correlation_mismatch")
        with self._transaction(write=True) as db:
            old = self._read(db, candidate.goal.goal_id)
            if not candidate_current(candidate, old) or not book.valid(lease):
                raise GoalConflict("stale_step_claim")
            self._validate_plan_authorization(old, authorization, conversation_id, origin, catalog)
            if authorization.risk is Risk.LOCAL_CHANGE and not book.has_exclusive(lease):
                raise GoalConflict("effect_requires_exclusive_resource")
            steps = tuple(replace(s, lifecycle=GoalLifecycle.RUNNING, attempt_id=trace.attempt_id,
                                  local_effect=authorization.risk is Risk.LOCAL_CHANGE)
                          if s.step_id == trace.step_id else s for s in old.steps)
            new = replace(old, lifecycle=GoalLifecycle.RUNNING, steps=steps,
                          version=old.version + 1)
            self._write_state(db, old, new)
            return new

    def _claimed_step(self, db, lease, request, conversation_id):
        trace = lease.correlation
        state = self._read(db, trace.goal.goal_id)
        self._check_plan_correlation(state, trace, conversation_id, request)
        step = next(s for s in state.steps if s.step_id == trace.step_id)
        if step.lifecycle is not GoalLifecycle.RUNNING or step.attempt_id != trace.attempt_id:
            raise GoalConflict("stale_or_inactive_attempt")
        return state, step

    def revalidate_plan_authorization(self, auth, conversation_id, *, origin, catalog,
                                      lease, book):
        """The existing Worker boundary consumes the claimed, live attempt once."""
        from .core import Authorization
        from .scheduler import Lease, ReservationBook
        if (not isinstance(auth, Authorization) or not isinstance(lease, Lease)
                or not isinstance(book, ReservationBook) or auth.correlation != lease.correlation):
            return False
        try:
            self._scope(auth.request, origin)
            with self._transaction() as db:
                state, _ = self._claimed_step(db, lease, auth.request, conversation_id)
                self._validate_plan_authorization(state, auth, conversation_id, origin, catalog,
                                                  claimed=True)
                return book.start_once(lease)
        except ValueError:
            return False

    def renew_attempt(self, auth, conversation_id, *, origin, catalog, lease, book, ttl_s):
        """Renew only the current started read attempt; never extend its deadline."""
        from .core import Authorization, Risk
        if (not isinstance(auth, Authorization) or auth.correlation != lease.correlation
                or auth.risk is not Risk.READ):
            return False
        try:
            self._scope(auth.request, origin)
            with self._transaction() as db:
                state, _ = self._claimed_step(db, lease, auth.request, conversation_id)
                self._validate_plan_authorization(state, auth, conversation_id, origin, catalog,
                                                  claimed=True)
                return book.started(lease) and book.heartbeat(lease, ttl_s=ttl_s)
        except ValueError:
            return False

    def revalidate_local_effect(self, auth, conversation_id, *, origin, catalog, lease, book):
        """One final live Core check at the registered local mutation boundary.

        The adapter invokes this immediately before its synchronous mutation.
        Admission is linearized here; cancellation after admission is uncertain,
        not proof of rollback. Stage 11 supplies durable effect reconciliation.
        """
        from .core import Risk
        if auth.correlation != lease.correlation or auth.risk is not Risk.LOCAL_CHANGE:
            return False
        try:
            self._scope(auth.request, origin)
            with self._transaction() as db:
                state, step = self._claimed_step(db, lease, auth.request, conversation_id)
                self._validate_plan_authorization(state, auth, conversation_id, origin, catalog,
                                                  claimed=True)
                return step.local_effect and book.effect_once(lease)
        except ValueError:
            return False

    def finish_step(self, lease, book, authorization, outcome, conversation_id, *,
                         origin, catalog):
        """Accept a result once, only for the current Core claim and live lease."""
        from .core import Authorization
        from .worker import Receipt
        if not isinstance(authorization, Authorization) or authorization.correlation != lease.correlation:
            raise GoalConflict("invalid_step_authorization")
        request = authorization.request
        self._scope(request, origin)
        with self._transaction(write=True) as db:
            old, step = self._claimed_step(db, lease, request, conversation_id)
            if not book.valid(lease):
                raise GoalConflict("expired_attempt")
            self._validate_plan_authorization(old, authorization, conversation_id, origin, catalog,
                                              claimed=True)
            accepted = (book.started(lease) and isinstance(outcome, Receipt)
                        and outcome.authorization == authorization
                        and authorization.proposal.matches_arguments(outcome.authorization.proposal.arguments)
                        and outcome.result.matches_execution(lease.correlation, authorization.proposal)
                        and (not step.local_effect or book.effect_started(lease))
                        and type(outcome.observed) in (str, int, float, bool)
                        and authorization.capability.result_kind.accepts(outcome.observed))
            evidence = (ContextReference("core_receipt", ":".join((old.identity.goal_id,
                         str(old.plan_version), step.step_id, lease.correlation.attempt_id))),
                        *outcome.result.evidence) if accepted else ()
            failure = (GoalLifecycle.UNKNOWN if step.local_effect and book.effect_started(lease)
                       else GoalLifecycle.FAILED)
            finished = replace(step, lifecycle=GoalLifecycle.SUCCEEDED if accepted else failure,
                               attempt_id=None, evidence=evidence,
                               observed=outcome.observed if accepted else None)
            steps = tuple(finished if s.step_id == step.step_id else s for s in old.steps)
            return self._commit_steps(db, old, steps)

    def _commit_steps(self, db, old, steps):
        new = self._aggregate_steps(replace(old, steps=steps, version=old.version + 1,
                                            lifecycle=GoalLifecycle.RUNNING))
        self._write_state(db, old, new)
        return new

    def _aggregate_steps(self, new):
        """Core derives lifecycle and accepted evidence for execution and plan reuse."""
        from .scheduler import ready_candidates
        steps = new.steps
        if all(s.lifecycle is GoalLifecycle.SUCCEEDED for s in steps):
            lifecycle = GoalLifecycle.SUCCEEDED
        elif any(s.lifecycle is GoalLifecycle.UNKNOWN for s in steps):
            lifecycle = GoalLifecycle.UNKNOWN
            # Fail closed on outstanding siblings while their physical leases
            # remain held. Their late outcomes cannot change this terminal goal.
            new = replace(new, steps=tuple(replace(s, lifecycle=GoalLifecycle.UNKNOWN
                          if s.local_effect else GoalLifecycle.CANCELLED, attempt_id=None)
                          if s.lifecycle is GoalLifecycle.RUNNING else s for s in steps))
        elif ready_candidates(new) or any(s.lifecycle is GoalLifecycle.RUNNING for s in steps):
            lifecycle = GoalLifecycle.RUNNING
        elif any(s.lifecycle is GoalLifecycle.SUCCEEDED for s in steps):
            lifecycle = GoalLifecycle.PARTIAL
        else:
            lifecycle = GoalLifecycle.FAILED
        if lifecycle in (GoalLifecycle.SUCCEEDED, GoalLifecycle.PARTIAL):
            new = replace(new, lifecycle=lifecycle,
                          evidence=tuple(ref for s in steps for ref in s.evidence),
                          result_reference=ContextReference("goal_receipt", new.identity.goal_id))
        else:
            new = replace(new, lifecycle=lifecycle)
        return new

    def abandon_step(self, lease, book, request, conversation_id, *, origin, catalog):
        """Close an expired/finished attempt; the scheduler retains physical leases until exit."""
        from .capability import EffectKind
        self._scope(request, origin)
        if not book.contains(lease):
            raise GoalConflict("unknown_reservation")
        with self._transaction(write=True) as db:
            old, step = self._claimed_step(db, lease, request, conversation_id)
            action = self._bound_plan_action(old, lease.correlation, origin, claimed=True)
            if catalog.hub.validate(action).effect_kind not in (EffectKind.READ_ONLY, EffectKind.LOCAL_CHANGE):
                raise GoalConflict("effect_reconciliation_required")
            target = GoalLifecycle.UNKNOWN if step.local_effect and book.effect_started(lease) else GoalLifecycle.FAILED
            steps = tuple(replace(s, lifecycle=target, attempt_id=None)
                          if s.step_id == step.step_id else s for s in old.steps)
            return self._commit_steps(db, old, steps)

    def record_direct(self, receipt, conversation_id, *, origin: RequestOrigin):
        """Record an accepted non-reflex short result, not a second execution path.

        Caller must use the existing Core/Worker acceptance boundary first.
        The durable record contains the actual accepted typed observation.
        """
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
        if isinstance(receipt.observed, ContextReference) and receipt.observed.kind in CONTROL_REFERENCES:
            raise ValueError("control reference is not a result artifact")
        ref = ContextReference("core_receipt", request.request_id)
        artifact = (receipt.observed,) if isinstance(receipt.observed, ContextReference) else ()
        evidence = tuple(dict.fromkeys((ref,) + receipt.result.evidence + artifact))
        state = GoalState(GoalIdentity(uuid4().hex, self._owner_id, self._profile_id),
                          conversation_id, request.request_id, auth.capability.capability_id,
                          TaskShape.DIRECT, lifecycle=GoalLifecycle.SUCCEEDED,
                          steps=(GoalStep(uuid4().hex, GoalLifecycle.SUCCEEDED, evidence),),
                          result_reference=ref, evidence=evidence, result_value=receipt.observed,
                          source_references=tuple(ref for ref in request.context if ref.kind not in CONTROL_REFERENCES))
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
            "no_goal_to_cancel": "İptal edilecek açık hedef yok.",
            "no_goal_to_pause": "Duraklatılabilecek hedef yok.",
            "no_goal_to_resume": "Sürdürülecek duraklatılmış hedef yok.",
            "no_open_goal": "Bu işlem için uygun açık hedef yok.",
            "stale_question": "Bu hedef sorusu artık açık değil; işlem yapılmadı.",
            "question_relation_mismatch": "Yanıt bekleyen hedef işlemiyle uyuşmadı; işlem yapılmadı.",
            "question_candidate_changed": "Bu hedef önceki sorunun güncel adayı değil; yeni talimat ver.",
            "invalid_source_answer": "Kaynak yanıtı doğrulanmadı; işlem yapılmadı.",
            "goal_store_unavailable": "Hedef kayıtlarına erişilemiyor; hiçbir görev değiştirilmedi.",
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
