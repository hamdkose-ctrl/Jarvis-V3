"""Read-only conversation context assembled from the single Memory owner.

History is data, not an instruction or a current reference observation.
No model calls, interpretation, goal state, or authorization live here.
"""

from dataclasses import dataclass, field

from .memory import HistoryTurn, Memory, Preference
from .request import ContextReference, Request, RequestOrigin, require_identifier


@dataclass(frozen=True, slots=True)
class ConversationContext:
    conversation_id: str
    request: Request = field(repr=False)
    history: tuple[HistoryTurn, ...] = field(repr=False)
    preferences: tuple[Preference, ...] = field(repr=False)

    def __post_init__(self):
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

    @property
    def selected_references(self) -> tuple[ContextReference, ...]:
        # Never promote historical attachments to current trusted references.
        return self.request.context


def build_context(memory: Memory, conversation_id: str, request: Request, *,
                  origin: RequestOrigin, history_limit=20) -> ConversationContext:
    if not isinstance(memory, Memory) or not isinstance(origin, RequestOrigin):
        raise ValueError("trusted context owners required")
    origin.check(request)
    history, preferences = memory.context_data(conversation_id, request, limit=history_limit)
    return ConversationContext(conversation_id, request, history, preferences)
