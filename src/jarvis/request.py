"""Shared Request envelope. Data only; never an authorization or routing decision."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID


class RequestSource(StrEnum):
    TEXT = "text"
    VOICE = "voice"
    UI = "ui"
    PHONE = "phone"


def _nonempty(value: str, name: str) -> None:
    if type(value) is not str or not value.strip():
        raise ValueError(f"invalid {name}")


def _identifier(value: str, name: str) -> None:
    if type(value) is not str:
        raise ValueError(f"invalid {name}")
    try:
        if UUID(value).hex != value:
            raise ValueError
    except ValueError:
        raise ValueError(f"invalid {name}") from None


@dataclass(frozen=True, slots=True)
class ContextReference:
    """Opaque source reference, not an instruction or proof of access."""

    kind: str
    reference_id: str = field(repr=False)

    def __post_init__(self) -> None:
        _nonempty(self.kind, "reference kind")
        _nonempty(self.reference_id, "reference id")


@dataclass(frozen=True, slots=True)
class UIInput:
    """Explicit UI action identity; domain arguments belong to later contracts."""

    action_id: str

    def __post_init__(self) -> None:
        _nonempty(self.action_id, "UI action id")


@dataclass(frozen=True, slots=True)
class Request:
    request_id: str
    session_id: str
    owner_id: str
    profile_id: str
    source: RequestSource
    created_at: datetime
    text: str | None = field(default=None, repr=False)
    ui: UIInput | None = field(default=None, repr=False)
    context: tuple[ContextReference, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        _identifier(self.request_id, "request id")
        _identifier(self.session_id, "session id")
        _nonempty(self.owner_id, "owner id")
        _nonempty(self.profile_id, "profile id")
        if not isinstance(self.source, RequestSource):
            raise ValueError("invalid request source")
        if (not isinstance(self.created_at, datetime)
                or self.created_at.utcoffset() != timedelta(0)):
            raise ValueError("request time must be UTC")
        if (self.text is None) == (self.ui is None):
            raise ValueError("request requires exactly one input")
        if self.text is not None:
            _nonempty(self.text, "request text")
        elif self.source is not RequestSource.UI or not isinstance(self.ui, UIInput):
            raise ValueError("invalid typed UI input")
        if type(self.context) is not tuple or not all(
                isinstance(item, ContextReference) for item in self.context):
            raise ValueError("invalid context references")
