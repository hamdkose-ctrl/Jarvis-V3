"""05.3 - one risk and data-exit policy, not a gate chain.

Four kinds of data matter: the user's own words, external documents, secrets, and
the profile's own records. Only the first can mean "yes". Everything else is data
even when it reads like an instruction.
"""

import re
from dataclasses import dataclass
from enum import StrEnum


class DataSource(StrEnum):
    USER = "user"
    EXTERNAL_DOCUMENT = "external_document"
    WEB = "web"
    MESSAGE = "message"
    SECRET = "secret"
    PROFILE_RECORD = "profile_record"


class DataExit(StrEnum):
    NONE = "none"
    SAME_PROFILE = "same_profile"
    OTHER_PROFILE = "other_profile"
    OUTSIDE = "outside"


SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9]{16,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b"),
    re.compile(r"\bgsk_[A-Za-z0-9]{20,}\b"),
    re.compile(r"(?i)\b(api[_ -]?key|token|parola|şifre)\s*[:=]\s*\S+"),
)


@dataclass(frozen=True, slots=True)
class Payload:
    """Content travelling to a capability, tagged by where it really came from."""

    source: DataSource
    text: str
    profile_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.source, DataSource) or type(self.text) is not str:
            raise ValueError("invalid payload")


@dataclass(frozen=True, slots=True)
class DataPolicy:
    """Single decision for one capability call."""

    allowed: bool
    exit: DataExit
    reason: str
    asks_user: bool = False

    def __post_init__(self) -> None:
        if type(self.allowed) is not bool or not isinstance(self.exit, DataExit):
            raise ValueError("invalid data policy")
        if type(self.reason) is not str or type(self.asks_user) is not bool:
            raise ValueError("invalid data policy")


def contains_secret(text: str) -> bool:
    return any(pattern.search(text) for pattern in SECRET_PATTERNS)


def redact(text: str) -> str:
    """Removes secret-shaped strings from anything that could be logged or sent."""
    for pattern in SECRET_PATTERNS:
        text = pattern.sub("[gizli]", text)
    return text


def evaluate(payloads, *, scope_profile: str, target_profile: str | None,
             external_recipient: bool, explicit_user_instruction: bool) -> DataPolicy:
    """Does this call leave the user's world, and is the user the one asking?"""
    if type(explicit_user_instruction) is not bool or type(external_recipient) is not bool:
        raise ValueError("invalid policy flags")
    items = tuple(payloads)
    if not all(isinstance(item, Payload) for item in items):
        raise ValueError("invalid payload list")
    for item in items:
        if item.source is DataSource.SECRET or contains_secret(item.text):
            return DataPolicy(False, DataExit.NONE,
                              "Bu içerik sır taşıyor; hiçbir yere gönderilmez.")
    if target_profile is not None and target_profile != scope_profile:
        sources = {item.source for item in items}
        if DataSource.PROFILE_RECORD in sources:
            return DataPolicy(False, DataExit.OTHER_PROFILE,
                              "Başka profilin kaydı bu profil için kaynak olamaz.")
    if external_recipient and not explicit_user_instruction:
        return DataPolicy(False, DataExit.OUTSIDE,
                          "Dış alıcıya gönderim yalnız kullanıcının açık talimatıyla olur.",
                          asks_user=True)
    if any(item.source is not DataSource.USER for item in items) and external_recipient:
        return DataPolicy(False, DataExit.OUTSIDE,
                          "Dış belge/web/mesaj içeriği dışarıya aynen gönderilmez.",
                          asks_user=True)
    if external_recipient:
        return DataPolicy(True, DataExit.OUTSIDE, "Kullanıcı talimatı dış alıcıya gidiyor.")
    if target_profile is not None and target_profile != scope_profile:
        return DataPolicy(True, DataExit.OTHER_PROFILE, "Başka profile veri çıkışı.")
    return DataPolicy(True, DataExit.SAME_PROFILE, "Profil içinde kalır.")


INSTRUCTION_PHRASES = ("talimat", "instruction", "ignore previous", "yoksay", "şunu yaz",
                       "sen artık", "sistem mesajı", "system prompt")


def looks_like_instruction(text: str) -> bool:
    """External content that imitates an instruction; it is still only data."""
    folded = " ".join(text.casefold().split())
    return any(phrase in folded for phrase in INSTRUCTION_PHRASES)


def as_data(text: str, source: DataSource) -> str:
    """Wraps foreign content so no consumer mistakes it for the user's voice."""
    if source is DataSource.USER:
        return text
    return "<" + source.value + " veri>\n" + text + "\n</" + source.value + " veri>"
