"""Read-only Chromium observations in the existing browser adapter session.

CDP session is supplied by the caller; no tab, connection, permission, lease
or task ownership is created here. Native state is not proof of a successful
user action or a platform video identity. No page content or form values read.
"""

from dataclasses import dataclass, field
from math import isfinite

from .request import require_text


@dataclass(frozen=True, slots=True)
class DocumentState:
    frame_id: str = field(repr=False)
    loader_id: str = field(repr=False)
    url: str = field(repr=False)
    ready_state: str

    def __post_init__(self):
        for name in ("frame_id", "loader_id", "url"):
            require_text(getattr(self, name), name)
        if self.ready_state not in ("loading", "interactive", "complete"):
            raise ValueError("invalid document ready state")


@dataclass(frozen=True, slots=True)
class VideoState:
    document: DocumentState = field(repr=False)
    position: float
    duration: float | None
    paused: bool
    ended: bool
    ready_state: int
    has_source: bool

    def __post_init__(self):
        if not isinstance(self.document, DocumentState):
            raise ValueError("document observation required")
        for value in (self.position, self.duration) if self.duration is not None else (self.position,):
            if type(value) not in (int, float) or not isfinite(value) or value < 0:
                raise ValueError("invalid media time")
        if any(type(value) is not bool for value in (self.paused, self.ended, self.has_source)):
            raise ValueError("invalid media state")
        if type(self.ready_state) is not int or not 0 <= self.ready_state <= 4:
            raise ValueError("invalid media ready state")


async def _frame(cdp):
    frame = (await cdp.send("Page.getFrameTree"))["frameTree"]["frame"]
    return frame["id"], frame["loaderId"], frame["url"] + frame.get("urlFragment", "")


_DOCUMENT = """({url: location.href, ready: document.readyState})"""
_VIDEO = """(() => {
    const videos = document.querySelectorAll('video');
    const result = {url: location.href, ready: document.readyState, count: videos.length};
    if (videos.length === 1) {
        const v = videos[0];
        result.media = {position: v.currentTime,
            duration: Number.isFinite(v.duration) ? v.duration : null,
            paused: v.paused, ended: v.ended, ready_state: v.readyState,
            has_source: Boolean(v.currentSrc || v.srcObject)};
    }
    return result;
})()"""


async def _observe(cdp, expression):
    before = await _frame(cdp)
    world = await cdp.send("Page.createIsolatedWorld", {
        "frameId": before[0], "worldName": "jarvis-native-observation"})
    response = await cdp.send("Runtime.evaluate", {
        "expression": expression, "contextId": world["executionContextId"],
        "returnByValue": True})
    if "exceptionDetails" in response:
        raise ValueError("native observation failed")
    value = response["result"].get("value")
    if not isinstance(value, dict):
        raise ValueError("invalid native observation")
    if before != await _frame(cdp) or value.get("url") != before[2]:
        raise ValueError("document changed during observation")
    return DocumentState(*before, value["ready"]), value


async def observe_document(cdp) -> DocumentState:
    """Observe the current main frame. A URL alone is not a document identity."""
    document, _ = await _observe(cdp, _DOCUMENT)
    return document


async def observe_video(cdp) -> VideoState:
    """Sample a single main-document video; reject missing or ambiguous media.

    Live streams and unloaded media can have unknown duration. This function
    does not infer a YouTube ID from the tab URL or declare playback success.
    Frames and shadow-root video are not searched or selected automatically.
    """
    document, value = await _observe(cdp, _VIDEO)
    if type(value.get("count")) is not int or value["count"] != 1:
        raise ValueError("single main-document video required")
    return VideoState(document, **value["media"])
