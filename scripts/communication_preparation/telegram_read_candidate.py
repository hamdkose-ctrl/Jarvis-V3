"""TDLib personal-account read experiment; no login, send, read-receipt or SDK."""
from dataclasses import dataclass, field

from scripts.communication_preparation.provider_evidence import successful_object


def _id(value, *, positive=False):
    if type(value) is not int or not 0 < abs(value) < 2**53 or (positive and value < 0):
        raise ValueError("invalid_identity")
    return value


@dataclass(frozen=True)
class HistoryItem:
    message_id: int = field(repr=False)
    unix_seconds: int
    content_type: str
    text: str | None = field(repr=False)


@dataclass(frozen=True)
class HistoryPage:
    account_id: int = field(repr=False)
    chat_id: int = field(repr=False)
    items: tuple[HistoryItem, ...] = field(repr=False)
    # A short/empty page is not a guarantee that the whole history was read.


class TelegramReadCandidate:
    """call(request) is an already authorized, account-bound TDLib JSON client.

    Request/reply correlation, authorization lifecycle and session isolation
    belong to that owner. This candidate does not call login or viewMessages.
    Only private and basic/supergroup chats are in this experiment's scope.
    """
    def __init__(self, call, account_id):
        self._call = call
        self._account_id = _id(account_id, positive=True)

    def _read(self, method, expected, **arguments):
        result = self._call(dict(arguments, **{"@type": method}))
        if not successful_object(result) or result.get("@type") != expected:
            raise ValueError("unexpected_tdlib_result")
        return result

    def _account(self):
        self._read("getAuthorizationState", "authorizationStateReady")
        user = self._read("getMe", "user")
        kind = user.get("type")
        if (_id(user.get("id"), positive=True) != self._account_id
                or not successful_object(kind) or kind.get("@type") != "userTypeRegular"):
            raise ValueError("account_mismatch")

    def _chat(self, chat_id, peer_kind, peer_id):
        chat = self._read("getChat", "chat", chat_id=chat_id)
        kind = chat.get("type")
        fields = {"chatTypePrivate": "user_id", "chatTypeBasicGroup": "basic_group_id",
                  "chatTypeSupergroup": "supergroup_id"}
        if (peer_kind not in fields or _id(chat.get("id")) != chat_id
                or not successful_object(kind) or kind.get("@type") != peer_kind
                or _id(kind.get(fields[peer_kind]), positive=True) != peer_id
                or (peer_kind == "chatTypeSupergroup" and kind.get("is_channel") is not False)):
            raise ValueError("chat_identity_mismatch")

    def history_page(self, chat_id, *, peer_kind, peer_id, from_message_id=0, limit=50, only_local=True):
        """One explicitly scoped page. No completeness, seen or delivery claim."""
        _id(chat_id)
        _id(peer_id, positive=True)
        if (type(peer_kind) is not str or peer_kind not in ("chatTypePrivate", "chatTypeBasicGroup", "chatTypeSupergroup")
                or type(from_message_id) is not int or not 0 <= from_message_id < 2**53
                or type(limit) is not int or not 1 <= limit <= 100 or type(only_local) is not bool):
            raise ValueError("invalid_history_scope")
        self._account()
        self._chat(chat_id, peer_kind, peer_id)
        response = self._read("getChatHistory", "messages", chat_id=chat_id,
                              from_message_id=from_message_id, offset=0, limit=limit, only_local=only_local)
        messages = response.get("messages")
        if type(messages) is not list or len(messages) > limit:
            raise ValueError("invalid_history_page")
        items = []
        previous = from_message_id + 1 if from_message_id else 2**53
        for item in messages:
            if (not successful_object(item) or item.get("@type") != "message"
                    or _id(item.get("chat_id")) != chat_id):
                raise ValueError("wrong_message_chat")
            mid = _id(item.get("id"), positive=True)
            stamp, content = item.get("date"), item.get("content")
            if mid >= previous or type(stamp) is not int or stamp <= 0 or not successful_object(content):
                raise ValueError("invalid_history_item")
            kind = content.get("@type")
            if type(kind) is not str or not kind:
                raise ValueError("invalid_content_type")
            text = None
            if kind == "messageText":
                formatted = content.get("text")
                if (not successful_object(formatted) or formatted.get("@type") != "formattedText"
                        or type(formatted.get("text")) is not str):
                    raise ValueError("invalid_message_text")
                text = formatted["text"]
            items.append(HistoryItem(mid, stamp, kind, text))
            previous = mid
        self._chat(chat_id, peer_kind, peer_id)
        self._account()
        return HistoryPage(self._account_id, chat_id, tuple(items))
