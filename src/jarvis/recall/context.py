"""Read-only conversation context assembled from the single Memory owner.

History is data, not an instruction or a current reference observation.
No model calls, interpretation, goal state, or authorization live here.
"""

from dataclasses import dataclass, field, replace

from jarvis.candidates import Candidate, CandidateKind, CandidateSnapshot, ReferenceResolution, resolve_reference
from jarvis.catalog import Catalog
from jarvis.core_goals import GoalCard, GoalQuestion, MAX_CARDS
from jarvis.recall.memory import Experience, HistoryTurn, Knowledge, Memory, OpenQuestion, Preference
from jarvis.request import ContextReference, Request, RequestOrigin, require_identifier, require_references


DEFAULT_HISTORY_LIMIT = 20
RECALL_CANDIDATE_LIMIT = 12
RECALL_SELECTED_LIMIT = 4
MAX_HISTORY = 6
SHORT_FIELD_LIMIT = 160


def clip_model_field(text: str) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= SHORT_FIELD_LIMIT else flat[:SHORT_FIELD_LIMIT - 1] + "…"


def trimmed(turn: HistoryTurn) -> HistoryTurn:
    """Bounded copy for the model view: the stored records themselves are untouched."""
    text = turn.request.text
    reply = turn.reply
    clipped_text = None if text is None else clip_model_field(text)
    clipped_reply = None if reply is None else clip_model_field(reply)
    if clipped_text == text and clipped_reply == reply:
        return turn
    return replace(turn, request=replace(turn.request, text=clipped_text), reply=clipped_reply)


@dataclass(frozen=True, slots=True)
class ConversationContext:
    conversation_id: str
    request: Request = field(repr=False)
    history: tuple[HistoryTurn, ...] = field(repr=False)
    preferences: tuple[Preference, ...] = field(repr=False)
    candidates: CandidateSnapshot | None = field(default=None, repr=False)
    catalog: Catalog | None = field(default=None, repr=False)
    open_question: OpenQuestion | None = field(default=None, repr=False)
    question_sources: tuple[HistoryTurn, ...] = field(default=(), repr=False)
    goal_cards: tuple[GoalCard, ...] = field(default=(), repr=False)
    goal_questions: tuple[GoalQuestion, ...] = field(default=(), repr=False)
    more_goal_cards: bool = False
    recalled_knowledge: tuple[Knowledge, ...] = field(default=(), repr=False)
    recalled_events: tuple[HistoryTurn, ...] = field(default=(), repr=False)
    recalled_experiences: tuple[Experience, ...] = field(default=(), repr=False)

    private_replies: frozenset[str] = field(default_factory=frozenset, repr=False)
    background_results: tuple[tuple[str, str], ...] = field(default=(), repr=False)

    def without_private_replies(self):
        if not self.private_replies:
            return self
        def visible(turn):
            return turn.request.request_id not in self.private_replies
        return replace(self, history=tuple(t if visible(t) else HistoryTurn(t.request) for t in self.history),
                       question_sources=tuple(t for t in self.question_sources if visible(t)),
                       private_replies=frozenset())

    def current_session_model_view(self):
        """Keep an active exchange without exporting persisted transcript or references."""
        session_id = self.request.session_id
        history = tuple(turn for turn in self.history if turn.request.session_id == session_id)
        sources = tuple(turn for turn in self.question_sources if turn.request.session_id == session_id)
        visible = {turn.request.request_id for turn in (*history, *sources)}
        question = self.open_question
        if question is not None and question.request_id not in visible and not sources:
            question, sources = None, ()
        observed = {turn.request.request_id for turn in (*history, *sources) if turn.reply is not None}
        candidates = self.candidates
        if candidates is not None:
            candidates = replace(candidates, candidates=tuple(
                item for item in candidates.candidates
                if item.kind is not CandidateKind.LAST_OUTPUT or item.candidate_id in observed))
        return replace(self, preferences=(), history=history, open_question=question,
                       question_sources=sources, candidates=candidates, background_results=())

    def __post_init__(self) -> None:
        require_identifier(self.conversation_id, "conversation id")
        if not isinstance(self.request, Request):
            raise ValueError("invalid context request")
        if type(self.history) is not tuple or not all(
                isinstance(turn, HistoryTurn) and
                (turn.request.owner_id, turn.request.profile_id) ==
                (self.request.owner_id, self.request.profile_id) and
                turn.request.request_id != self.request.request_id for turn in self.history):
            raise ValueError("invalid context history")
        if self.background_results:
            ids = {turn.request.request_id for turn in self.history}
            if (type(self.background_results) is not tuple or len(self.background_results) > MAX_HISTORY
                    or any(type(item) is not tuple or len(item) != 2 or type(item[0]) is not str
                           or item[0] not in ids or type(item[1]) is not str or not item[1].strip()
                           for item in self.background_results)):
                raise ValueError("invalid background result view")
        elif type(self.background_results) is not tuple:
            raise ValueError("invalid background result view")
        if type(self.preferences) is not tuple or not all(
                isinstance(item, Preference) for item in self.preferences):
            raise ValueError("invalid context preferences")
        if type(self.recalled_knowledge) is not tuple or not all(
                isinstance(item, Knowledge) and item.updated_at <= self.request.created_at
                for item in self.recalled_knowledge):
            raise ValueError("invalid recalled knowledge")
        if type(self.recalled_experiences) is not tuple or not all(
                isinstance(item, Experience) and item.updated_at <= self.request.created_at
                for item in self.recalled_experiences):
            raise ValueError("invalid recalled experience")
        if type(self.recalled_events) is not tuple or not all(
                isinstance(item, HistoryTurn) and item.reply is None
                and (item.request.owner_id, item.request.profile_id) ==
                (self.request.owner_id, self.request.profile_id)
                and item.request.created_at < self.request.created_at
                and item.request.request_id != self.request.request_id
                for item in self.recalled_events):
            raise ValueError("invalid recalled events")
        if self.candidates is not None and not isinstance(self.candidates, CandidateSnapshot):
            raise ValueError("invalid context candidates")
        if self.catalog is not None and not isinstance(self.catalog, Catalog):
            raise ValueError("invalid context catalog")
        if self.open_question is not None and (
                not isinstance(self.open_question, OpenQuestion)
                or self.open_question.conversation_id != self.conversation_id
                or self.open_question.request_id == self.request.request_id):
            raise ValueError("invalid open question")
        if type(self.question_sources) is not tuple or any(
                not isinstance(turn, HistoryTurn) or turn.reply is None or
                (turn.request.owner_id, turn.request.profile_id) !=
                (self.request.owner_id, self.request.profile_id)
                for turn in self.question_sources):
            raise ValueError("invalid question sources")
        if self.question_sources and self.open_question is None:
            raise ValueError("question sources require a pending question")
        if type(self.goal_cards) is not tuple or len(self.goal_cards) > MAX_CARDS or not all(
                isinstance(card, GoalCard) and (card.identity.owner_id, card.identity.profile_id,
                card.conversation_id) == (self.request.owner_id, self.request.profile_id,
                self.conversation_id) for card in self.goal_cards):
            raise ValueError("invalid goal cards")
        if len({card.identity.goal_id for card in self.goal_cards}) != len(self.goal_cards):
            raise ValueError("duplicate goal cards")
        if (type(self.more_goal_cards) is not bool or type(self.goal_questions) is not tuple
                or len(self.goal_questions) > MAX_CARDS or not all(
                    isinstance(q, GoalQuestion) and q.conversation_id == self.conversation_id
                    and q.request_id != self.request.request_id for q in self.goal_questions)
                or len({q.request_id for q in self.goal_questions}) != len(self.goal_questions)):
            raise ValueError("invalid goal questions or page")

    @property
    def goal_references(self) -> tuple[ContextReference, ...]:
        return tuple(card.reference for card in self.goal_cards) + tuple(q.reference for q in self.goal_questions)

    @property
    def selected_references(self) -> tuple[ContextReference, ...]:
        # Never promote historical attachments to current trusted references.
        return self.request.context

    @property
    def available_references(self) -> tuple[ContextReference, ...]:
        """Current candidates only; history can never become a current reference."""
        return () if self.candidates is None else self.candidates.references()

    def resolve(self, reference: ContextReference) -> ReferenceResolution:
        if self.candidates is None:
            raise ValueError("no trusted candidate snapshot")
        return resolve_reference(reference, self.candidates)

    @property
    def question_outputs(self) -> tuple[ContextReference, ...]:
        """Only still-observed outputs that existed before the pending question."""
        question = self.open_question
        if question is None or question.reference_kind != "last_output":
            return ()
        previous = {turn.request.request_id for turn in self.question_sources}
        return tuple(ref for ref in self.available_references
                     if ref.kind == question.reference_kind and ref.reference_id in previous)

    def requires_user_question(self) -> bool:
        """Candidates exist, but nothing is selected yet: ask, do not guess."""
        return bool(self.available_references) and not self.request.context

    @property
    def model_history(self) -> tuple[HistoryTurn, ...]:
        """Bounded history for the model view; source text stays separate from the request."""
        return tuple(trimmed(turn) for turn in self.history[-MAX_HISTORY:])

    @property
    def model_question_sources(self) -> tuple[HistoryTurn, ...]:
        """Original observed sources outside the recent model window."""
        recent = {turn.request.request_id for turn in self.history[-MAX_HISTORY:]}
        known = {ref.reference_id for ref in self.question_outputs}
        return tuple(trimmed(turn) for turn in self.question_sources
                     if turn.request.request_id in known and turn.request.request_id not in recent)

    @property
    def awaiting_answer(self) -> bool:
        """An explicit earlier answer closes the question; a new visit alone never does."""
        return self.open_question is not None and self.request.context == ()


def build_context(memory: Memory, conversation_id: str, request: Request, *,
                  origin: RequestOrigin, history_limit=DEFAULT_HISTORY_LIMIT,
                  candidates: CandidateSnapshot | None = None,
                  catalog: Catalog | None = None,
                  observe_outputs: bool = False,
                  goal_cards: tuple[GoalCard, ...] = (),
                  goal_questions: tuple[GoalQuestion, ...] = (), more_goal_cards=False,
                  include_recall: bool = False) -> ConversationContext:
    """Assemble one package from existing owners; it never creates or infers data."""
    if not isinstance(memory, Memory) or not isinstance(origin, RequestOrigin):
        raise ValueError("trusted context owners required")
    origin.check(request)
    if candidates is not None:
        if not isinstance(candidates, CandidateSnapshot):
            raise ValueError("trusted candidate snapshot required")
        if (candidates.owner_id, candidates.profile_id) != (request.owner_id, request.profile_id):
            raise ValueError("candidate profile mismatch")
        require_references(origin.available_references)
        if not set(candidates.references()) <= set(origin.available_references):
            raise ValueError("candidate not observed by trusted origin")
    if catalog is not None and not isinstance(catalog, Catalog):
        raise ValueError("trusted catalog required")
    if type(observe_outputs) is not bool or (observe_outputs and candidates is not None):
        raise ValueError("choose one trusted candidate source")
    if type(include_recall) is not bool:
        raise ValueError("invalid recall policy")
    history, preferences, question, sources, private = memory.context_data(
        conversation_id, request, limit=history_limit, question_limit=MAX_HISTORY)
    context = ConversationContext(conversation_id, request, history, preferences, candidates, catalog,
                                  question, sources, goal_cards, goal_questions, more_goal_cards,
                                  private_replies=private)
    # Do not turn a reply derived from broad recall into default history
    # or an actionable output reference. Reselect its underlying data instead.
    context = context.without_private_replies()
    if observe_outputs:
        # Memory is the existing trusted owner of these local output observations.
        # Preserve original question candidates independently of the recent window.
        observed = {turn.request.request_id: turn for turn in context.question_sources}
        observed.update((turn.request.request_id, turn) for turn in context.history[-MAX_HISTORY:]
                        if turn.reply_at is not None and turn.reply_at <= request.created_at)
        candidates = CandidateSnapshot(
            request.owner_id, request.profile_id, request.created_at,
            tuple(Candidate(CandidateKind.LAST_OUTPUT, turn.request.request_id,
                            conversation_id + ":" + turn.request.created_at.isoformat(),
                            "local_conversation_history") for turn in observed.values()))
        context = replace(context, candidates=candidates)
    if not set(context.goal_references) <= set(origin.available_references):
        raise ValueError("goal not observed by trusted origin")
    return with_recall(memory, context) if include_recall else context


def with_recall(memory: Memory, context: ConversationContext, *, include_local_only=True) -> ConversationContext:
    """Read current, bounded recall candidates without changing the decision view."""
    recent = tuple(turn.request.request_id for turn in context.history[-MAX_HISTORY:])
    facts, events, experiences = memory.recall(
        context.conversation_id, context.request, exclude=recent,
        limit=RECALL_CANDIDATE_LIMIT, semantic_candidates=True, include_local_only=include_local_only)
    return replace(context, recalled_knowledge=facts, recalled_events=events,
                   recalled_experiences=experiences)
