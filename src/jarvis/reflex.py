"""The 06.1 text protocol: exact input becomes a proposal, never permission or an effect."""

from unicodedata import normalize

from .decision import ActionProposal, Argument
from .request import Request, RequestSource


_MUTE = ActionProposal("voice.mute")  # Jarvis voice, not job cancellation or Windows volume.
_CLOCK = ActionProposal("clock.read", (Argument("zone", "local"),))
_DATE = ActionProposal("date.read", (Argument("zone", "local"),))
_EXACT = {
    "sus": _MUTE,
    "mute": _MUTE,
    "saat kaç": _CLOCK,
    "saat kaç?": _CLOCK,
    "tarih ne": _DATE,
    "tarih ne?": _DATE,
}


def propose_reflex(request: Request) -> ActionProposal | None:
    """Match the entire local text input, with no model, context, or device access."""
    text = request.text
    if request.source is not RequestSource.TEXT or request.context or text is None or len(text) > 64:
        return None
    normalized = normalize("NFC", text).replace("İ", "i").lower()
    # Only horizontal ASCII whitespace is a separator; embedded lines/punctuation are not.
    words = [word for word in normalized.replace("\t", " ").split(" ") if word]
    exact = _EXACT.get(" ".join(words))
    if exact is not None:
        return exact
    match words:
        case ["sesi", percent, "yap"]:
            digits = percent.removeprefix("%")
        case ["sesi", "yüzde", digits, "yap"]:
            pass
        case _:
            return None
    if not (1 <= len(digits) <= 3 and digits.isascii() and digits.isdecimal()):
        return None
    level = int(digits)
    return ActionProposal("pc.set_volume", (Argument("level", level),)) if level <= 100 else None
