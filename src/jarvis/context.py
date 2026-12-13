"""Read-only conversation context assembled from the single Memory owner.

History is data, not an instruction or a current reference observation.
No model calls, interpretation, goal state, or authorization live here.
"""

from dataclasses import dataclass, field

from .candidates import CandidateSnapshot, ReferenceResolution, resolve_reference
from .catalog import Catalog
from .core_goals import GoalCard, MAX_CARDS
from .memory import Experience, HistoryTurn, Knowledge, Memory, OpenQuestion, Preference
from .request import ContextReference, Request, RequestOrigin, require_identifier, require_references


DEFAULT_HISTORY_LIMIT = 20
MODEL_HISTORY_LIMIT = 6
RECALL_CANDIDATE_LIMIT = 12
RECALL_SELECTED_LIMIT = 4
# Short context: recent turns and short field text, so history cannot swamp the request.
SHORT_FIELD_LIMIT = 200


def trimmed(turn: HistoryTurn) -> HistoryTurn:
    """Bounded copy for the model view: the stored records themselves are untouched."""
    text = turn.request.text
    reply = turn.reply
    clipped_text = None if text is None else text[:SHORT_FIELD_LIMIT]
    clipped_reply = None if reply is None else reply[:SHORT_FIELD_LIMIT]
    if clipped_text == text and clipped_reply == reply:
        return turn
    from dataclasses import replace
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
    goal_cards: tuple[GoalCard, ...] = field(default=(), repr=False)
    recalled_knowledge: tuple[Knowledge, ...] = field(default=(), repr=False)
    recalled_events: tuple[HistoryTurn, ...] = field(default=(), repr=False)
    recalled_experiences: tuple[Experience, ...] = field(default=(), repr=False)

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
        if type(self.goal_cards) is not tuple or len(self.goal_cards) > MAX_CARDS or not all(
                isinstance(card, GoalCard) and (card.identity.owner_id, card.identity.profile_id,
                card.conversation_id) == (self.request.owner_id, self.request.profile_id,
                self.conversation_id) for card in self.goal_cards):
            raise ValueError("invalid goal cards")
        if len({card.identity.goal_id for card in self.goal_cards}) != len(self.goal_cards):
            raise ValueError("duplicate goal cards")

    @property
    def goal_references(self) -> tuple[ContextReference, ...]:
        return tuple(card.reference for card in self.goal_cards)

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
        previous = set()
        for turn in self.history:
            if turn.request.request_id == question.request_id:
                return tuple(ref for ref in self.available_references
                             if ref.kind == question.reference_kind and ref.reference_id in previous)
            if turn.reply is not None:
                previous.add(turn.request.request_id)
        return ()

    def requires_user_question(self) -> bool:
        """Candidates exist, but nothing is selected yet: ask, do not guess."""
        return bool(self.available_references) and not self.request.context

    @property
    def model_history(self) -> tuple[HistoryTurn, ...]:
        """Bounded history for the model view; source text stays separate from the request."""
        return tuple(trimmed(turn) for turn in self.history)

    @property
    def awaiting_answer(self) -> bool:
        """An explicit earlier answer closes the question; a new visit alone never does."""
        return self.open_question is not None and self.request.context == ()


def build_context(memory: Memory, conversation_id: str, request: Request, *,
                  origin: RequestOrigin, history_limit=DEFAULT_HISTORY_LIMIT,
                  candidates: CandidateSnapshot | None = None,
                  catalog: Catalog | None = None,
                  goal_cards: tuple[GoalCard, ...] = (),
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
    history, preferences = memory.context_data(conversation_id, request, limit=history_limit)
    if type(include_recall) is not bool:
        raise ValueError("invalid recall policy")
    knowledge, events, experiences = memory.recall(conversation_id, request, exclude=tuple(
        item.request.request_id for item in history[-MODEL_HISTORY_LIMIT:]),
        limit=RECALL_CANDIDATE_LIMIT, semantic_candidates=True) if include_recall else ((), (), ())
    context = ConversationContext(conversation_id, request, history, preferences, candidates, catalog,
                                  memory.open_question(conversation_id), goal_cards, knowledge, events, experiences)
    if not set(context.goal_references) <= set(origin.available_references):
        raise ValueError("goal not observed by trusted origin")
    return context
