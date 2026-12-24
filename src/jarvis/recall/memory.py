"""Single profile-local Memory owner. Historical data is never permission or task state."""

from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime
import json
import heapq
import sqlite3
from uuid import uuid4

from jarvis.datapolicy import contains_secret
from jarvis.retrieval import literal_score, observed_record_names, terms, words
from jarvis.paths import ProfilePaths
from jarvis.request import (
    ContextReference, Request, RequestOrigin, RequestSource, UIInput,
    require_identifier, require_text, require_utc,
)


@dataclass(frozen=True, slots=True)
class KnowledgeForget:
    key: str = field(repr=False)
    version: int
    selected: str
    # Pin exact requests and reply timestamps, not only the displayed counts.
    turns: tuple[tuple[str, tuple[tuple[str, str | None], ...]], ...] = field(repr=False)

    @property
    def conversations(self) -> tuple[tuple[str, int], ...]:
        return tuple((cid, len(rows) + sum(reply_at is not None for _, reply_at in rows))
                     for cid, rows in self.turns)


class _ForgetScopeConflict(Exception):
    """Preserving an unselected conversation or another record requires stopping."""


@dataclass(frozen=True, slots=True)
class HistoryTurn:
    request: Request = field(repr=False)
    reply: str | None = field(default=None, repr=False)
    reply_provider: str | None = None
    reply_model: str | None = None
    reply_at: datetime | None = None

    def __post_init__(self):
        if not isinstance(self.request, Request):
            raise ValueError("invalid historical request")
        if self.reply is None:
            if any(value is not None for value in (self.reply_provider, self.reply_model, self.reply_at)):
                raise ValueError("reply metadata without reply")
        else:
            require_text(self.reply, "reply")
            if self.reply_provider is not None or self.reply_model is not None:
                require_text(self.reply_provider, "reply provider")
                require_text(self.reply_model, "reply model")
            require_utc(self.reply_at)
            if self.reply_at < self.request.created_at:
                raise ValueError("reply precedes request")


@dataclass(frozen=True, slots=True)
class Preference:
    key: str = field(repr=False)
    value: str = field(repr=False)
    version: int
    updated_at: datetime

    def __post_init__(self):
        require_text(self.key, "preference key")
        require_text(self.value, "preference value")
        require_utc(self.updated_at)
        if type(self.version) is not int or self.version < 1:
            raise ValueError("invalid preference version")


@dataclass(frozen=True, slots=True)
class Knowledge:
    """Explicit, sourced profile-local information; never a command or permission."""
    key: str = field(repr=False)
    value: str = field(repr=False)
    source: str = field(repr=False)
    version: int
    updated_at: datetime

    def __post_init__(self):
        require_text(self.key, "knowledge key")
        require_text(self.value, "knowledge value")
        require_text(self.source, "knowledge source")
        require_utc(self.updated_at)
        if type(self.version) is not int or self.version < 1:
            raise ValueError("invalid knowledge version")


@dataclass(frozen=True, slots=True)
class Experience:
    """Explicit feedback on one verified Core attempt, never a generalized rule."""
    attempt_id: str
    goal_id: str
    conversation_id: str
    execution_request_id: str
    capability_id: str
    useful: bool
    feedback: str = field(repr=False)
    version: int
    updated_at: datetime

    def __post_init__(self):
        for value in (self.attempt_id, self.goal_id, self.conversation_id, self.execution_request_id):
            require_identifier(value, "experience source")
        require_text(self.capability_id, "experience capability")
        require_text(self.feedback, "experience feedback")
        require_utc(self.updated_at)
        if type(self.useful) is not bool or type(self.version) is not int or self.version < 1:
            raise ValueError("invalid experience")


@dataclass(frozen=True, slots=True)
class OpenQuestion:
    """A pending reference question; it is not a request, a task or a source."""

    conversation_id: str
    request_id: str
    reference_kind: str
    asked_at: datetime
    answered_by: str | None = None

    def __post_init__(self):
        require_identifier(self.conversation_id, "conversation id")
        require_identifier(self.request_id, "request id")
        require_text(self.reference_kind, "reference kind")
        require_utc(self.asked_at)
        if self.answered_by is not None:
            require_identifier(self.answered_by, "answering request id")


@dataclass(frozen=True, slots=True)
class OriginalReply:
    """The same turn's reply before optional broad recall, with independent provenance."""

    text: str = field(repr=False)
    provider_id: str
    model_id: str
    sources: tuple[tuple[str, str], ...] = field(default=(), repr=False)


class Memory:
    """Local SQLite only; the trusted caller supplies the actual profile.

    No model access, inference, task authority, background thread or connection pool.
    Every operation uses a short transaction. Historical references are provenance,
    not current observations or authorization.
    """

    def __init__(self, profile: ProfilePaths):
        if not isinstance(profile, ProfilePaths):
            raise ValueError("trusted profile required")
        self._profile = profile
        self._profile_id = profile.root.name
        require_text(self._profile_id, "profile id")
        self._path = profile.data_dir / "memory.sqlite3"

    @contextmanager
    def _transaction(self, *, write=False):
        self._profile.data_dir.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self._path, timeout=5, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA secure_delete = ON")
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                raise ValueError("unsupported memory journal")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    # Do not silently adopt or overwrite an unknown database.
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone():
                        raise ValueError("unknown memory schema")
                    db.execute("CREATE TABLE scope (owner_id TEXT NOT NULL, profile_id TEXT NOT NULL)")
                    db.execute("INSERT INTO scope VALUES (?, ?)", ("local", self._profile_id))
                    db.execute("""CREATE TABLE conversations (
                        id TEXT PRIMARY KEY NOT NULL, created_at TEXT NOT NULL)""")
                    db.execute("""CREATE TABLE turns (
                        sequence INTEGER PRIMARY KEY,
                        conversation_id TEXT NOT NULL REFERENCES conversations(id),
                        request_id TEXT UNIQUE NOT NULL, session_id TEXT NOT NULL,
                        source TEXT NOT NULL, created_at TEXT NOT NULL,
                        text TEXT, ui_action TEXT, references_json TEXT NOT NULL,
                        reply TEXT, reply_provider TEXT, reply_model TEXT, reply_at TEXT,
                        CHECK ((text IS NULL) != (ui_action IS NULL)))""")
                    db.execute("CREATE INDEX turns_conversation ON turns(conversation_id, sequence)")
                    db.execute("""CREATE TABLE preferences (
                        key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL,
                        version INTEGER NOT NULL CHECK(version > 0), updated_at TEXT NOT NULL)""")
                elif version not in (1, 2, 3, 4, 5, 6, 7, 8, 9):
                    raise ValueError("unsupported memory schema version")
                if version in (0, 1):
                    db.execute("""CREATE TABLE questions (
                        sequence INTEGER PRIMARY KEY,
                        conversation_id TEXT NOT NULL REFERENCES conversations(id),
                        request_id TEXT NOT NULL,
                        reference_kind TEXT NOT NULL,
                        asked_at TEXT NOT NULL,
                        answered_by TEXT,
                        UNIQUE (conversation_id, request_id))""")
                    db.execute("PRAGMA user_version = 2")
                scope = db.execute("SELECT owner_id, profile_id FROM scope").fetchall()
                if len(scope) != 1 or tuple(scope[0]) != ("local", self._profile_id):
                    raise ValueError("memory profile mismatch")
                if version in (0, 1, 2):
                    db.execute("""CREATE TABLE knowledge (
                        version INTEGER PRIMARY KEY AUTOINCREMENT,
                        key TEXT UNIQUE NOT NULL, value TEXT NOT NULL,
                        source TEXT NOT NULL, updated_at TEXT NOT NULL)""")
                    db.execute("PRAGMA user_version = 3")
                if version < 5:
                    db.execute("""CREATE TABLE experiences (
                        version INTEGER PRIMARY KEY AUTOINCREMENT,
                        attempt_id TEXT UNIQUE NOT NULL, goal_id TEXT NOT NULL,
                        conversation_id TEXT NOT NULL REFERENCES conversations(id),
                        execution_request_id TEXT NOT NULL REFERENCES turns(request_id),
                        capability_id TEXT NOT NULL,
                        useful INTEGER NOT NULL CHECK(useful IN (0,1)),
                        feedback TEXT NOT NULL, updated_at TEXT NOT NULL)""")
                if version in (4, 5, 6):
                    db.execute("DROP INDEX reply_sources_origin")
                    db.execute("ALTER TABLE reply_sources RENAME TO old_reply_sources")
                if version < 7:
                    db.execute("""CREATE TABLE reply_sources (
                        request_id TEXT NOT NULL REFERENCES turns(request_id) ON DELETE CASCADE,
                        kind TEXT NOT NULL CHECK(kind IN ('knowledge','event','preference','experience','reply','recall')),
                        source_id TEXT NOT NULL,
                        PRIMARY KEY(request_id, kind, source_id))""")
                    db.execute("CREATE INDEX reply_sources_origin ON reply_sources(kind, source_id)")
                    if version in (4, 5, 6):
                        db.execute("INSERT INTO reply_sources SELECT * FROM old_reply_sources")
                        db.execute("DROP TABLE old_reply_sources")
                    # Never recycle a preference revision after deletion. No tombstone
                    # with the former key or value is necessary.
                    db.execute("ALTER TABLE scope ADD COLUMN preference_serial INTEGER NOT NULL DEFAULT 0")
                    db.execute("UPDATE scope SET preference_serial=(SELECT COALESCE(MAX(version),0) FROM preferences)")
                if version < 8:
                    db.execute("ALTER TABLE turns ADD COLUMN original_reply TEXT")
                    db.execute("ALTER TABLE reply_sources ADD COLUMN is_original INTEGER "
                               "NOT NULL DEFAULT 1 CHECK(is_original IN (0,1))")
                    db.execute("PRAGMA user_version = 8")
                if version < 9:
                    db.execute("ALTER TABLE conversations ADD COLUMN local_only INTEGER "
                               "NOT NULL DEFAULT 0 CHECK(local_only IN (0,1))")
                    db.execute("PRAGMA user_version = 9")
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    @staticmethod
    def _limit(limit):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("invalid memory limit")
        return limit

    @staticmethod
    def _conversation(db, conversation_id):
        require_identifier(conversation_id, "conversation id")
        if db.execute("SELECT 1 FROM conversations WHERE id=?", (conversation_id,)).fetchone() is None:
            raise ValueError("unknown conversation")

    def create_conversation(self, created_at: datetime, *, local_only: bool = False) -> str:
        require_utc(created_at)
        if type(local_only) is not bool:
            raise ValueError("invalid conversation data policy")
        conversation_id = uuid4().hex
        with self._transaction(write=True) as db:
            db.execute("INSERT INTO conversations (id, created_at, local_only) VALUES (?, ?, ?)",
                       (conversation_id, created_at.isoformat(), int(local_only)))
        return conversation_id

    def prepare_model_conversation(self, conversation_id: str, *, local_only: bool) -> bool:
        """A trusted local session may narrow, never widen, conversation disclosure."""
        require_identifier(conversation_id, "conversation id")
        if type(local_only) is not bool:
            raise ValueError("invalid conversation data policy")
        with self._transaction(write=local_only) as db:
            row = db.execute("SELECT local_only FROM conversations WHERE id=?", (conversation_id,)).fetchone()
            if row is None:
                raise ValueError("unknown conversation")
            if local_only and not row[0]:
                db.execute("UPDATE conversations SET local_only=1 WHERE id=?", (conversation_id,))
            return local_only or not bool(row[0])

    def conversations(self, *, limit=100) -> tuple[str, ...]:
        limit = self._limit(limit)
        with self._transaction() as db:
            return tuple(row[0] for row in db.execute(
                "SELECT id FROM conversations ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)))

    def require_conversation(self, conversation_id: str):
        with self._transaction() as db:
            self._conversation(db, conversation_id)

    def _turn(self, row) -> HistoryTurn:
        refs = json.loads(row["references_json"])
        if type(refs) is not list or any(type(ref) is not list or len(ref) != 2 for ref in refs):
            raise ValueError("invalid historical references")
        request = Request(
            row["request_id"], row["session_id"], "local", self._profile_id,
            RequestSource(row["source"]), datetime.fromisoformat(row["created_at"]),
            text=row["text"], ui=None if row["ui_action"] is None else UIInput(row["ui_action"]),
            context=tuple(ContextReference(*ref) for ref in refs))
        return HistoryTurn(request, row["reply"], row["reply_provider"], row["reply_model"],
                           None if row["reply_at"] is None else datetime.fromisoformat(row["reply_at"]))

    def record_request(self, conversation_id: str, request: Request, *, origin: RequestOrigin) -> bool:
        """Atomically record first delivery; exact replays may not enter the session again."""
        if not isinstance(origin, RequestOrigin):
            raise ValueError("trusted request origin required")
        origin.check(request)
        if request.owner_id != "local" or request.profile_id != self._profile_id:
            raise ValueError("memory request scope mismatch")
        with self._transaction(write=True) as db:
            self._conversation(db, conversation_id)
            previous = db.execute("SELECT * FROM turns WHERE request_id=?", (request.request_id,)).fetchone()
            if previous is not None:
                if previous["conversation_id"] != conversation_id or self._turn(previous).request != request:
                    raise ValueError("conflicting historical request")
                return False
            db.execute("""INSERT INTO turns
                (conversation_id, request_id, session_id, source, created_at, text, ui_action, references_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (conversation_id, request.request_id, request.session_id, request.source.value,
                 request.created_at.isoformat(), request.text,
                 None if request.ui is None else request.ui.action_id,
                 json.dumps([[ref.kind, ref.reference_id] for ref in request.context], ensure_ascii=True)))
        return True

    def record_reply(self, conversation_id: str, request_id: str, text: str, *,
                     provider_id: str | None, model_id: str | None, created_at: datetime,
                     memory_sources: tuple[tuple[str, str], ...] = (),
                     original: OriginalReply | None = None):
        require_identifier(request_id, "request id")
        with self._transaction(write=True) as db:
            self._conversation(db, conversation_id)
            row = db.execute("SELECT * FROM turns WHERE conversation_id=? AND request_id=?",
                             (conversation_id, request_id)).fetchone()
            if row is None:
                raise ValueError("unknown historical request")
            sources = self._reply_source_set(db, row, memory_sources)
            previous = self._turn(row)
            require_text(text, "reply")
            entry = HistoryTurn(previous.request, text, provider_id, model_id, created_at)
            original_payload = None
            original_sources = sources
            if original is not None:
                HistoryTurn(previous.request, original.text, original.provider_id,
                            original.model_id, created_at)
                original_sources = self._reply_source_set(db, row, original.sources)
                if not original_sources < sources:
                    raise ValueError("original reply must precede additional recall")
                original_payload = json.dumps([original.text, original.provider_id, original.model_id])
            edges = {(kind, source_id, int((kind, source_id) in original_sources))
                     for kind, source_id in sources}
            if previous.reply is not None:
                recorded = set(tuple(item) for item in db.execute(
                    "SELECT kind, source_id, is_original FROM reply_sources WHERE request_id=?",
                    (request_id,)))
                if previous != entry or recorded != edges or row["original_reply"] != original_payload:
                    raise ValueError("conflicting historical reply")
                return
            db.execute("""UPDATE turns SET reply=?, reply_provider=?, reply_model=?, reply_at=?,
                          original_reply=? WHERE conversation_id=? AND request_id=?""",
                       (text, provider_id, model_id, created_at.isoformat(), original_payload,
                        conversation_id, request_id))
            db.executemany("INSERT INTO reply_sources VALUES (?, ?, ?, ?)",
                           ((request_id, *edge) for edge in sorted(edges)))

    @staticmethod
    def _reply_source_set(db, row, sources):
        if type(sources) is not tuple:
            raise ValueError("invalid memory sources")
        validated = set()
        for item in sources:
            if type(item) is not tuple or len(item) != 2:
                raise ValueError("invalid memory source")
            kind, source_id = item
            require_text(source_id, "memory source id")
            if kind == "knowledge":
                found = db.execute("SELECT 1 FROM knowledge WHERE CAST(version AS TEXT)=?",
                                   (source_id,)).fetchone()
            elif kind == "experience":
                found = db.execute("SELECT 1 FROM experiences WHERE CAST(version AS TEXT)=?",
                                   (source_id,)).fetchone()
            elif kind == "preference":
                # Check the exact in-flight revision, then store its stable
                # key so explicit deletion clears replies across all revisions.
                revision, _, source_id = source_id.partition(":")
                found = db.execute("SELECT 1 FROM preferences WHERE key=? AND CAST(version AS TEXT)=?",
                                   (source_id, revision)).fetchone()
            elif kind in ("event", "reply", "recall"):
                require_identifier(source_id, "memory event id")
                found = db.execute("SELECT reply_at FROM turns WHERE request_id=? AND sequence<?",
                                   (source_id, row["sequence"])).fetchone()
                if kind == "reply" and (found is None or found[0] is None
                        or datetime.fromisoformat(found[0]) > datetime.fromisoformat(row["created_at"])):
                    raise ValueError("reply source no longer visible")
            else:
                raise ValueError("invalid memory source kind")
            if found is None:
                raise ValueError("memory source no longer exists")
            validated.add((kind, source_id))
        return validated

    @staticmethod
    def _invalidate_replies(db, kind, source_ids, *, only_in=None):
        # Follow only actual response dependencies. A historical user statement
        # is not its assistant reply and does not inherit the reply's sources.
        pending = [(kind, str(source_id)) for source_id in source_ids]
        visited = set()
        while pending:
            edge = pending.pop()
            if edge in visited:
                continue
            visited.add(edge)
            dependents = db.execute(
                "SELECT source.request_id, source.is_original, turn.original_reply, turn.conversation_id "
                "FROM reply_sources source JOIN turns turn ON turn.request_id=source.request_id "
                "WHERE source.kind=? AND source.source_id=?", edge).fetchall()
            for request_id, is_original, original, conversation_id in dependents:
                if only_in is not None and conversation_id not in only_in:
                    raise _ForgetScopeConflict
                pending.append(("reply", request_id))
                if not is_original and original is not None:
                    # Only the answer authored with broad recall is invalid.
                    # A later reply that actually saw it still invalidates.
                    db.execute("UPDATE turns SET reply=?, reply_provider=?, reply_model=?, original_reply=NULL "
                               "WHERE request_id=?", (*json.loads(original), request_id))
                    db.execute("DELETE FROM reply_sources WHERE request_id=? AND is_original=0",
                               (request_id,))
                else:
                    db.execute("UPDATE turns SET reply=NULL, reply_provider=NULL, reply_model=NULL, "
                               "reply_at=NULL, original_reply=NULL WHERE request_id=?", (request_id,))
                    db.execute("DELETE FROM reply_sources WHERE request_id=?", (request_id,))

    def ask(self, conversation_id: str, request_id: str, *, reference_kind: str,
            asked_at: datetime) -> OpenQuestion:
        """Record one open question. It never becomes context, permission or a task."""
        require_identifier(request_id, "request id")
        require_text(reference_kind, "reference kind")
        require_utc(asked_at)
        with self._transaction(write=True) as db:
            self._conversation(db, conversation_id)
            previous = db.execute(
                "SELECT * FROM questions WHERE conversation_id=? AND request_id=?",
                (conversation_id, request_id)).fetchone()
            if previous is not None:
                entry = self._question(previous)
                if entry.reference_kind != reference_kind:
                    raise ValueError("conflicting open question")
                return entry
            db.execute(
                "INSERT INTO questions (conversation_id, request_id, reference_kind, asked_at) "
                "VALUES (?, ?, ?, ?)", (conversation_id, request_id, reference_kind, asked_at.isoformat()))
            return OpenQuestion(conversation_id, request_id, reference_kind, asked_at, None)

    def open_question(self, conversation_id: str) -> OpenQuestion | None:
        """The newest unanswered question; only an explicit answer may close it."""
        with self._transaction() as db:
            self._conversation(db, conversation_id)
            row = db.execute(
                "SELECT * FROM questions WHERE conversation_id=? AND answered_by IS NULL "
                "ORDER BY sequence DESC LIMIT 1", (conversation_id,)).fetchone()
            return None if row is None else self._question(row)

    def answer_question(self, conversation_id: str, request_id: str, *, answered_by: str):
        """Close the question by the exact request that answered it; nothing else closes it."""
        require_identifier(request_id, "request id")
        require_identifier(answered_by, "answering request id")
        with self._transaction(write=True) as db:
            self._conversation(db, conversation_id)
            row = db.execute(
                "SELECT * FROM questions WHERE conversation_id=? AND request_id=?",
                (conversation_id, request_id)).fetchone()
            if row is None:
                raise ValueError("unknown open question")
            if row["answered_by"] is not None:
                raise ValueError("question already answered")
            if answered_by == request_id:
                raise ValueError("question cannot answer itself")
            if db.execute("SELECT 1 FROM turns WHERE conversation_id=? AND request_id=?",
                          (conversation_id, answered_by)).fetchone() is None:
                raise ValueError("unknown answering request")
            db.execute("UPDATE questions SET answered_by=? WHERE conversation_id=? AND request_id=?",
                       (answered_by, conversation_id, request_id))

    @staticmethod
    def _question(row) -> OpenQuestion:
        return OpenQuestion(row["conversation_id"], row["request_id"], row["reference_kind"],
                            datetime.fromisoformat(row["asked_at"]), row["answered_by"])

    def existing_turn_ids(self, conversation_id: str, request_ids: tuple[str, ...]) -> frozenset[str]:
        """Match only requested turn IDs, independently of the history display limit."""
        require_identifier(conversation_id, "conversation id")
        if not request_ids:
            return frozenset()
        for request_id in request_ids:
            require_identifier(request_id, "request id")
        with self._transaction() as db:
            rows = db.execute("""SELECT request_id FROM turns
                                 WHERE conversation_id=? AND request_id IN (SELECT value FROM json_each(?))""",
                              (conversation_id, json.dumps(request_ids)))
            return frozenset(row[0] for row in rows)

    def history(self, conversation_id: str, *, limit=20) -> tuple[HistoryTurn, ...]:
        limit = self._limit(limit)
        with self._transaction() as db:
            self._conversation(db, conversation_id)
            rows = db.execute("""SELECT * FROM turns WHERE conversation_id=?
                                 ORDER BY sequence DESC LIMIT ?""", (conversation_id, limit)).fetchall()
            return tuple(self._turn(row) for row in reversed(rows))

    def context_data(self, conversation_id: str, request: Request, *, limit=20, question_limit):
        """Read history, preferences and pending reference sources in one transaction."""
        limit = self._limit(limit)
        question_limit = self._limit(question_limit)
        if not isinstance(request, Request) or request.owner_id != "local" or request.profile_id != self._profile_id:
            raise ValueError("memory request scope mismatch")
        with self._transaction() as db:
            self._conversation(db, conversation_id)
            current = db.execute("SELECT * FROM turns WHERE conversation_id=? AND request_id=?",
                                 (conversation_id, request.request_id)).fetchone()
            if current is None or self._turn(current).request != request:
                raise ValueError("unknown or conflicting context request")
            rows = db.execute("""SELECT * FROM turns WHERE conversation_id=? AND sequence<?
                                 ORDER BY sequence DESC LIMIT ?""",
                              (conversation_id, current["sequence"], limit)).fetchall()
            history = []
            for row in reversed(rows):
                turn = self._turn(row)
                if turn.request.created_at > request.created_at:
                    continue
                # A reply arriving after this request was typed is not part of its past.
                if turn.reply_at is not None and turn.reply_at > request.created_at:
                    turn = HistoryTurn(turn.request)
                history.append(turn)
            preferences = tuple(item for item in self._preferences(db)
                                if item.updated_at <= request.created_at)
            pending = db.execute(
                """SELECT q.*, t.sequence AS turn_sequence, t.created_at AS question_created_at
                   FROM questions q JOIN turns t
                   ON q.conversation_id=t.conversation_id AND q.request_id=t.request_id
                   WHERE q.conversation_id=? AND q.answered_by IS NULL AND t.sequence<?
                   ORDER BY q.sequence DESC LIMIT 1""",
                (conversation_id, current["sequence"])).fetchone()
            question = None if pending is None else self._question(pending)
            sources = ()
            if question is not None and question.reference_kind == "last_output":
                # Reconstruct the same bounded window that existed when the question
                # request arrived. A reply added afterwards is not an original candidate.
                preceding = db.execute(
                    """SELECT * FROM turns WHERE conversation_id=? AND sequence<?
                       ORDER BY sequence DESC LIMIT ?""",
                    (conversation_id, pending["turn_sequence"], question_limit)).fetchall()
                cutoff = datetime.fromisoformat(pending["question_created_at"])
                sources = tuple(turn for row in reversed(preceding)
                                if (turn := self._turn(row)).reply_at is not None
                                and turn.reply_at <= cutoff)
            # Restrict the ancestry search to replies visible in this snapshot.
            # A recalled old statement can belong to this very conversation.
            # An explicit preference answer has a pre-recall fallback, unlike
            # ordinary replies shaped by a style preference. Hide the recalled value.
            replies = tuple(t.request.request_id for t in (*history, *sources) if t.reply is not None)
            restricted = frozenset(row[0] for row in db.execute("""
                WITH RECURSIVE ancestry(root, id) AS (
                    SELECT value, value FROM json_each(?)
                    UNION
                    SELECT a.root, s.source_id FROM ancestry a JOIN reply_sources s
                        ON s.request_id=a.id AND s.kind='reply'
                )
                SELECT DISTINCT root FROM ancestry a JOIN reply_sources s ON s.request_id=a.id
                WHERE s.kind IN ('knowledge','experience','recall')
                   OR (s.kind='preference' AND EXISTS (
                       SELECT 1 FROM turns t WHERE t.request_id=s.request_id
                         AND t.original_reply IS NOT NULL))
                   OR (s.kind='event' AND EXISTS (
                       SELECT 1 FROM turns t WHERE t.request_id=s.source_id AND t.conversation_id<>?))
                """, (json.dumps(replies), conversation_id))) if replies else frozenset()
            return tuple(history), preferences, question, sources, restricted

    def set_preference(self, key: str, value: str, *, updated_at: datetime) -> Preference:
        require_text(key, "preference key")
        require_text(value, "preference value")
        require_utc(updated_at)
        with self._transaction(write=True) as db:
            previous = db.execute("SELECT updated_at FROM preferences WHERE key=?", (key,)).fetchone()
            if previous and datetime.fromisoformat(previous[0]) > updated_at:
                raise ValueError("stale preference")
            version = db.execute("UPDATE scope SET preference_serial=preference_serial+1 "
                                 "RETURNING preference_serial").fetchone()[0]
            # Editing a style preference is not a request to erase conversations.
            # Its current version overrides older examples; explicit forget still
            # invalidates replies that may carry the preference.
            entry = Preference(key, value, version, updated_at)
            db.execute("""INSERT INTO preferences VALUES (?, ?, ?, ?)
                          ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                          version=excluded.version, updated_at=excluded.updated_at""",
                       (key, value, version, updated_at.isoformat()))
            return entry

    @staticmethod
    def _preference(row) -> Preference:
        return Preference(row["key"], row["value"], row["version"],
                          datetime.fromisoformat(row["updated_at"]))

    def _preferences(self, db) -> tuple[Preference, ...]:
        return tuple(map(self._preference, db.execute("SELECT * FROM preferences ORDER BY key")))

    def preferences(self) -> tuple[Preference, ...]:
        with self._transaction() as db:
            return self._preferences(db)

    def delete_preference(self, key: str) -> bool:
        require_text(key, "preference key")
        with self._transaction(write=True) as db:
            self._invalidate_replies(db, "preference", (key,))
            return db.execute("DELETE FROM preferences WHERE key=?", (key,)).rowcount == 1


    @staticmethod
    def _knowledge(row) -> Knowledge:
        return Knowledge(row["key"], row["value"], row["source"], row["version"],
                         datetime.fromisoformat(row["updated_at"]))

    def set_knowledge(self, key: str, value: str, *, source: str,
                      updated_at: datetime, expected_version: int | None = None) -> Knowledge:
        """Explicit local write, not a model suggestion or verified external fact.

        Creation requires an absent key; correction requires the current version.
        The caller labels provenance; the source text cannot authorize an action.
        """
        Knowledge(key, value, source, 1, updated_at)
        if expected_version is not None and (type(expected_version) is not int or expected_version < 1):
            raise ValueError("invalid expected knowledge version")
        with self._transaction(write=True) as db:
            row = db.execute("SELECT * FROM knowledge WHERE key=?", (key,)).fetchone()
            if row is None:
                if expected_version is not None:
                    raise ValueError("unknown knowledge key")
            else:
                previous = self._knowledge(row)
                if expected_version != previous.version or updated_at < previous.updated_at:
                    raise ValueError("stale knowledge correction")
                self._invalidate_replies(db, "knowledge", (previous.version,))
                db.execute("DELETE FROM knowledge WHERE key=?", (key,))
            cursor = db.execute(
                "INSERT INTO knowledge (key, value, source, updated_at) VALUES (?, ?, ?, ?)",
                (key, value, source, updated_at.isoformat()))
            return Knowledge(key, value, source, cursor.lastrowid, updated_at)

    def match_record(self, conversation_id: str, request: Request,
                     *, label: str, mention: str) -> Knowledge | Preference | None:
        """Resolve one observed label across local facts and preferences."""
        if not isinstance(request, Request):
            raise ValueError("trusted knowledge request required")
        require_text(label, "memory label")
        require_text(mention, "memory mention")
        label_words = words(label)
        names = observed_record_names(words(request.text or ""), words(mention))
        # A bare model label may corroborate a qualified, observed name but
        # can never add that bare label as a record candidate.
        terminals = {(name[-1],) for name in names} if len(names) > 1 else set()
        if label_words not in names and label_words not in terminals:
            return None
        with self._transaction() as db:
            self._conversation(db, conversation_id)
            current = db.execute("SELECT * FROM turns WHERE conversation_id=? AND request_id=?",
                                 (conversation_id, request.request_id)).fetchone()
            if current is None or self._turn(current).request != request:
                raise ValueError("unknown or conflicting knowledge request")
            matched = None
            cutoff = request.created_at.isoformat()
            for row in db.execute("""
                SELECT key, value, source, version, updated_at FROM knowledge WHERE updated_at<=?
                UNION ALL
                SELECT key, value, NULL, version, updated_at FROM preferences WHERE updated_at<=?
            """, (cutoff, cutoff)):
                key = words(row["key"])
                if key not in names:
                    if key in terminals:
                        return None  # Don't fall back to a conflicting, less specific name.
                    continue
                if matched is not None:
                    return None  # Ambiguity is independent of how the model wrote the label.
                if contains_secret(" ".join((row["key"], row["value"], row["source"] or ""))):
                    return None
                matched = self._preference(row) if row["source"] is None else self._knowledge(row)
            return matched

    def knowledge(self, *, limit=100) -> tuple[Knowledge, ...]:
        limit = self._limit(limit)
        with self._transaction() as db:
            return tuple(self._knowledge(row) for row in db.execute(
                "SELECT * FROM knowledge ORDER BY updated_at DESC, key LIMIT ?", (limit,)))

    @staticmethod
    def _knowledge_forget(db, key, version, selected):
        Memory._conversation(db, selected)
        fact = db.execute("SELECT source FROM knowledge WHERE key=? AND version=?", (key, version)).fetchone()
        if fact is None:
            return None
        source = tuple(row[0] for row in db.execute(
            "SELECT id FROM conversations WHERE id=? UNION "
            "SELECT conversation_id FROM turns WHERE request_id=?", (fact[0], fact[0])
        ))
        if len(source) > 1:
            raise ValueError("ambiguous source identity")
        targets = tuple(dict.fromkeys((*source, selected)))
        turns = tuple((cid, tuple(map(tuple, db.execute(
            "SELECT request_id, reply_at FROM turns WHERE conversation_id=? ORDER BY sequence", (cid,)
        )))) for cid in targets)
        return KnowledgeForget(key, version, selected, turns)

    def preview_knowledge_forget(self, key: str, *, expected_version: int,
                                 conversation_id: str) -> KnowledgeForget | None:
        require_text(key, "knowledge key")
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("invalid expected knowledge version")
        with self._transaction() as db:
            return self._knowledge_forget(db, key, expected_version, conversation_id)

    def apply_knowledge_forget(self, plan: KnowledgeForget) -> bool:
        """Clear only the confirmed transcript scope, or roll back all writes."""
        if not isinstance(plan, KnowledgeForget):
            raise ValueError("invalid forget plan")
        try:
            with self._transaction(write=True) as db:
                if self._knowledge_forget(db, plan.key, plan.version, plan.selected) != plan:
                    return False
                conversations = frozenset(cid for cid, _ in plan.turns)
                scope = json.dumps(tuple(conversations))
                if db.execute(
                    "SELECT 1 FROM experiences e JOIN turns t ON t.request_id=e.execution_request_id "
                    "WHERE t.conversation_id IN (SELECT value FROM json_each(?)) "
                    "UNION ALL SELECT 1 FROM knowledge k JOIN turns t ON t.request_id=k.source "
                    "JOIN conversations c ON c.id=t.conversation_id "
                    "WHERE c.local_only=1 AND k.version<>? "
                    "AND c.id IN (SELECT value FROM json_each(?)) LIMIT 1",
                    (scope, plan.version, scope),
                ).fetchone() is not None:
                    return False
                db.execute("DELETE FROM knowledge WHERE key=? AND version=?", (plan.key, plan.version))
                self._invalidate_replies(db, "knowledge", (plan.version,), only_in=conversations)
                events = tuple(request for _, rows in plan.turns for request, _ in rows)
                for kind in ("event", "recall", "reply"):
                    self._invalidate_replies(db, kind, events, only_in=conversations)
                for cid in conversations:
                    db.execute("DELETE FROM questions WHERE conversation_id=?", (cid,))
                    db.execute("DELETE FROM turns WHERE conversation_id=?", (cid,))
                return True
        except _ForgetScopeConflict:
            return False

    def delete_knowledge(self, key: str, *, expected_version: int) -> bool:
        require_text(key, "knowledge key")
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("invalid expected knowledge version")
        with self._transaction(write=True) as db:
            removed = db.execute("DELETE FROM knowledge WHERE key=? AND version=?",
                                 (key, expected_version)).rowcount == 1
            if removed:
                self._invalidate_replies(db, "knowledge", (expected_version,))
            return removed

    def delete_knowledge_source(self, source: str) -> int:
        """Remove all explicit knowledge derived from an exact source identity."""
        require_text(source, "knowledge source")
        with self._transaction(write=True) as db:
            versions = tuple(row[0] for row in db.execute(
                "SELECT version FROM knowledge WHERE source=?", (source,)))
            self._invalidate_replies(db, "knowledge", versions)
            return db.execute("DELETE FROM knowledge WHERE source=?", (source,)).rowcount


    def recall(self, conversation_id: str, request: Request, *, exclude=(), limit=4,
               semantic_candidates=False, include_local_only=True):
        """Relevant literal candidates across this profile, strictly as historical data.

        The caller must decide whether this data can leave the device. No
        assistant-generated historical reply is reused as a personal fact.
        """
        limit = self._limit(limit)
        if not isinstance(request, Request) or (request.owner_id, request.profile_id) != ("local", self._profile_id):
            raise ValueError("memory request scope mismatch")
        if type(semantic_candidates) is not bool or type(include_local_only) is not bool:
            raise ValueError("invalid candidate mode")
        with self._transaction() as db:
            self._conversation(db, conversation_id)
            current = db.execute("SELECT * FROM turns WHERE conversation_id=? AND request_id=?",
                                 (conversation_id, request.request_id)).fetchone()
            if current is None or self._turn(current).request != request:
                raise ValueError("unknown or conflicting recall request")
            return self._recall(db, current, request, exclude, limit, semantic_candidates, include_local_only)

    def _recall(self, db, current, request, exclude, limit, semantic_candidates, include_local_only):
        query = terms(request.text or "")
        if not request.text or (not query and not semantic_candidates):
            return (), (), ()
        def facts():
            for row in db.execute(
                    "SELECT k.* FROM knowledge k WHERE ? OR NOT EXISTS ("
                    "SELECT 1 FROM conversations c WHERE c.local_only=1 AND "
                    "(c.id=k.source OR c.id=(SELECT t.conversation_id FROM turns t "
                    "WHERE t.request_id=k.source)))", (int(include_local_only),)):
                entry = self._knowledge(row)
                if entry.updated_at > request.created_at or contains_secret(" ".join(
                        (entry.key, entry.value, entry.source))):
                    continue
                score = literal_score(query, entry.key, entry.value)
                if score or semantic_candidates:
                    yield score, entry.updated_at, entry.version, entry
        def events():
            for row in db.execute(
                    "SELECT t.* FROM turns t JOIN conversations c ON c.id=t.conversation_id "
                    "WHERE t.sequence<? AND t.text IS NOT NULL AND (c.local_only=0 OR ?)",
                    (current["sequence"], int(include_local_only))):
                turn = self._turn(row)
                past = turn.request
                if (past.request_id in exclude or past.created_at >= request.created_at
                        or contains_secret(past.text)):
                    continue
                score = literal_score(query, past.text)
                if score or semantic_candidates:
                    # Only the user's historical words; no model assertion or attachments.
                    yield score, past.created_at, row["sequence"], HistoryTurn(past)
        def experiences():
            for row in db.execute(
                    "SELECT e.* FROM experiences e JOIN conversations c ON c.id=e.conversation_id "
                    "WHERE c.local_only=0 OR ?", (int(include_local_only),)):
                entry = self._experience(row)
                if entry.updated_at > request.created_at or contains_secret(entry.feedback):
                    continue
                score = literal_score(query, entry.capability_id, entry.feedback)
                if score or semantic_candidates:
                    yield score, entry.updated_at, entry.version, entry
        ranked_facts = heapq.nlargest(limit, facts(), key=lambda item: item[:3])
        ranked_events = heapq.nlargest(limit, events(), key=lambda item: item[:3])
        ranked_experiences = heapq.nlargest(limit, experiences(), key=lambda item: item[:3])
        return (tuple(item[3] for item in ranked_facts), tuple(item[3] for item in ranked_events),
                tuple(item[3] for item in ranked_experiences))
    def forget_conversation(self, conversation_id: str) -> bool:
        """Clear a transcript and linked knowledge, keeping the conversation identity.

        Core may still own active goals under that ID; forgetting Memory must
        not orphan those goals. Unrelated copies are independent sources.
        """
        require_identifier(conversation_id, "conversation id")
        with self._transaction(write=True) as db:
            if db.execute("SELECT 1 FROM conversations WHERE id=?", (conversation_id,)).fetchone() is None:
                return False
            events = tuple(row[0] for row in db.execute(
                "SELECT request_id FROM turns WHERE conversation_id=?", (conversation_id,)))
            # Sources can explicitly identify a conversation or one of its turns.
            versions = tuple(row[0] for row in db.execute(
                "SELECT version FROM knowledge WHERE source=? OR source IN "
                "(SELECT request_id FROM turns WHERE conversation_id=?)",
                (conversation_id, conversation_id)))
            self._invalidate_replies(db, "knowledge", versions)
            self._invalidate_replies(db, "event", events)
            self._invalidate_replies(db, "recall", events)
            self._invalidate_replies(db, "reply", events)
            experience_versions = tuple(row[0] for row in db.execute(
                "SELECT version FROM experiences WHERE conversation_id=?", (conversation_id,)))
            self._invalidate_replies(db, "experience", experience_versions)
            db.execute("DELETE FROM experiences WHERE conversation_id=?", (conversation_id,))
            db.execute("DELETE FROM knowledge WHERE source=? OR source IN "
                       "(SELECT request_id FROM turns WHERE conversation_id=?)",
                       (conversation_id, conversation_id))
            db.execute("DELETE FROM questions WHERE conversation_id=?", (conversation_id,))
            db.execute("DELETE FROM turns WHERE conversation_id=?", (conversation_id,))
            return True


    @staticmethod
    def _experience(row) -> Experience:
        return Experience(row["attempt_id"], row["goal_id"], row["conversation_id"],
                          row["execution_request_id"], row["capability_id"], bool(row["useful"]),
                          row["feedback"], row["version"], datetime.fromisoformat(row["updated_at"]))

    def record_experience(self, conversation_id: str, goal_id: str, attempt_id: str,
                          request: Request, *, origin: RequestOrigin, useful: bool, feedback: str,
                          expected_version: int | None = None) -> Experience:
        """Explicit local feedback; read only the existing Core's verified evidence.

        No automatic policy or model-weight change. A rejected, interrupted,
        unknown or legacy receipt without an observation cannot create experience.
        """
        from jarvis.core_goals import AttemptStatus, GoalCore
        if not isinstance(origin, RequestOrigin):
            raise ValueError("trusted feedback origin required")
        origin.check(request)
        if (request.owner_id, request.profile_id) != ("local", self._profile_id):
            raise ValueError("experience profile mismatch")
        if request.text != feedback or type(useful) is not bool:
            raise ValueError("explicit feedback required")
        require_text(feedback, "feedback")
        if contains_secret(feedback):
            raise ValueError("secret feedback is not memory")
        require_identifier(attempt_id, "attempt id")
        if expected_version is not None and (type(expected_version) is not int or expected_version < 1):
            raise ValueError("invalid expected experience version")
        records = GoalCore(self._profile).execution_records(goal_id, conversation_id, request, origin=origin)
        record = next((item for item in records if item.attempt_id == attempt_id), None)
        if (record is None or record.status is not AttemptStatus.ACCEPTED
                or record.evidence is None or record.observed is None):
            raise ValueError("accepted Core evidence required")
        with self._transaction(write=True) as db:
            self._conversation(db, conversation_id)
            if db.execute("SELECT 1 FROM turns WHERE conversation_id=? AND request_id=?",
                          (conversation_id, record.request_id)).fetchone() is None:
                raise ValueError("experience source is not retained")
            row = db.execute("SELECT * FROM experiences WHERE attempt_id=?", (attempt_id,)).fetchone()
            if row is None:
                if expected_version is not None:
                    raise ValueError("unknown experience")
            else:
                previous = self._experience(row)
                if (expected_version != previous.version or request.created_at < previous.updated_at
                        or previous.goal_id != goal_id or previous.conversation_id != conversation_id):
                    raise ValueError("stale experience correction")
                self._invalidate_replies(db, "experience", (previous.version,))
                db.execute("DELETE FROM experiences WHERE attempt_id=?", (attempt_id,))
            cursor = db.execute("""INSERT INTO experiences
                (attempt_id, goal_id, conversation_id, execution_request_id, capability_id,
                 useful, feedback, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (attempt_id, goal_id, conversation_id, record.request_id, record.capability_id,
                 int(useful), feedback, request.created_at.isoformat()))
            return Experience(attempt_id, goal_id, conversation_id, record.request_id,
                              record.capability_id, useful, feedback, cursor.lastrowid, request.created_at)

    def experiences(self, *, limit=100) -> tuple[Experience, ...]:
        limit = self._limit(limit)
        with self._transaction() as db:
            return tuple(self._experience(row) for row in db.execute(
                "SELECT * FROM experiences ORDER BY updated_at DESC, version DESC LIMIT ?", (limit,)))

    def delete_experience(self, attempt_id: str, *, expected_version: int) -> bool:
        require_identifier(attempt_id, "attempt id")
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("invalid experience version")
        with self._transaction(write=True) as db:
            removed = db.execute("DELETE FROM experiences WHERE attempt_id=? AND version=?",
                                 (attempt_id, expected_version)).rowcount == 1
            if removed:
                self._invalidate_replies(db, "experience", (expected_version,))
            return removed
