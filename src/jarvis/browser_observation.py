"""Native Chromium observation and navigation on one synchronous CDP session.

CDP session is supplied by the caller; no tab, connection, permission, lease
or task ownership is created here. Native state is not proof of a successful
user action or a platform video identity. Text reads are explicitly scoped;
form values are not read. The caller owns the session thread and resource lease.
Navigation requires the existing Core admission and separately authorized URL/data scope.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from math import isfinite
from time import monotonic, sleep

from .request import require_text
from .web_evidence import PageObservation, require_web_url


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


def _frame(cdp):
    frame = (cdp.send("Page.getFrameTree"))["frameTree"]["frame"]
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


def _observe(cdp, expression, *, expected=None):
    before = _frame(cdp)
    if expected is not None and before != (expected.frame_id, expected.loader_id, expected.url):
        raise ValueError("document changed before observation")
    world = cdp.send("Page.createIsolatedWorld", {
        "frameId": before[0], "worldName": "jarvis-native-observation"})
    response = cdp.send("Runtime.evaluate", {
        "expression": expression, "contextId": world["executionContextId"],
        "returnByValue": True})
    if "exceptionDetails" in response:
        raise ValueError("native observation failed")
    value = response["result"].get("value")
    if not isinstance(value, dict):
        raise ValueError("invalid native observation")
    if before != _frame(cdp) or value.get("url") != before[2]:
        raise ValueError("document changed during observation")
    return DocumentState(*before, value["ready"]), value


def observe_document(cdp) -> DocumentState:
    """Observe the current main frame. A URL alone is not a document identity."""
    document, _ = _observe(cdp, _DOCUMENT)
    return document


def observe_video(cdp) -> VideoState:
    """Sample a single main-document video; reject missing or ambiguous media.

    Live streams and unloaded media can have unknown duration. This function
    does not infer a YouTube ID from the tab URL or declare playback success.
    Frames and shadow-root video are not searched or selected automatically.
    """
    document, value = _observe(cdp, _VIDEO)
    if type(value.get("count")) is not int or value["count"] != 1:
        raise ValueError("single main-document video required")
    return VideoState(document, **value["media"])


# Use the same native text guard for source regions and link labels.
# This is a conservative slice, not a general pixel-visibility or privacy check.
_PUBLIC_TEXT = """(root, limit, nodeLimit) => {
    const unsafe = 'form,input,textarea,select,option,button,[contenteditable],iframe,object,embed,[aria-hidden="true" i],[inert]';
    if (!(root instanceof HTMLElement) || root.closest(unsafe)) return null;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
    let count = 0;
    for (let node = root; node; node = walker.nextNode()) {
        if (++count > nodeLimit || node.matches(unsafe) || node.isContentEditable ||
            node.shadowRoot || node.localName.includes('-') || node.hasAttribute('is') ||
            !node.checkVisibility({opacityProperty: true, visibilityProperty: true,
                                   contentVisibilityAuto: true})) return null;
    }
    const text = root.innerText;
    return text.trim() && text.length <= limit ? text : null;
}"""

_REGION = """(selector, limit) => {
    const result = {url: location.href, ready: document.readyState};
    const reject = () => ({...result, readable: false});
    const roots = document.querySelectorAll(selector);
    if (roots.length !== 1 || document.designMode === 'on') return reject();
    const safeText = """ + _PUBLIC_TEXT + """;
    const text = safeText(roots[0], limit, 2000);
    return text === null ? reject() : {...result, readable: true, text};
}"""


def observe_public_region(cdp, *, expected: DocumentState, region: str,
                                max_chars: int) -> PageObservation:
    """Capture one explicitly scoped main/article in an authorized public tab.

    Caller owns public scope and the lease. These narrow structural checks
    do not establish privacy, page truth or pixel visibility. No partial text,
    ambiguous regions, hidden descendants, or editable controls are returned.
    Unsupported content must be reported as unreadable, not silently omitted.
    """
    if not isinstance(expected, DocumentState):
        raise ValueError("expected document observation required")
    require_web_url(expected.url)
    if type(region) is not str or region not in ("main", "article"):
        raise ValueError("unsupported source region")
    if type(max_chars) is not int or not 1 <= max_chars <= 100_000:
        raise ValueError("invalid source text limit")
    expression = f"({_REGION})({json.dumps(region)}, {max_chars})"
    document, value = _observe(cdp, expression, expected=expected)
    text = value.get("text")
    if value.get("readable") is not True or type(text) is not str or len(text) > max_chars:
        raise ValueError("source region unavailable")
    identity = json.dumps((document.frame_id, document.loader_id), separators=(",", ":"))
    return PageObservation(document.url, identity, datetime.now(timezone.utc), text)


@dataclass(frozen=True, slots=True)
class LinkCandidate:
    """A native resolved link address and visible-text candidate, not a click target."""

    label: str = field(repr=False)
    url: str = field(repr=False)

    def __post_init__(self):
        require_text(self.label, "link label")
        require_web_url(self.url)
        if len(self.label) > 500 or len(self.url) > 4096:
            raise ValueError("link candidate exceeds bounds")


@dataclass(frozen=True, slots=True)
class PublicLinks:
    document: DocumentState = field(repr=False)
    links: tuple[LinkCandidate, ...] = field(repr=False)
    omitted: int

    def __post_init__(self):
        if not isinstance(self.document, DocumentState):
            raise ValueError("document observation required")
        if type(self.links) is not tuple or len(self.links) > 100 or not all(
                isinstance(link, LinkCandidate) for link in self.links):
            raise ValueError("invalid link candidates")
        if type(self.omitted) is not int or self.omitted < 0:
            raise ValueError("invalid omitted link count")


_LINKS = """(selector, limit) => {
    const result = {url: location.href, ready: document.readyState};
    const roots = document.querySelectorAll(selector);
    if (roots.length !== 1 || document.designMode === 'on') return result;
    const root = roots[0];
    if (!(root instanceof HTMLElement)) return result;
    const safeText = """ + _PUBLIC_TEXT + """;
    const anchors = root.querySelectorAll('a[href]');
    if (anchors.length > 2000) return result;
    const links = [];
    for (const a of anchors) {
        if (links.length === limit) break;
        if (!(a instanceof HTMLAnchorElement) || a.hasAttribute('download')) continue;
        const url = a.href;
        if (!['http:', 'https:'].includes(a.protocol) || a.username || a.password ||
            url.length > 4096) continue;
        const text = safeText(a, 500, 100);
        if (text === null) continue;
        const label = text.trim();
        // The label is visible-text data, not the computed accessible name.
        // Do not choose from a conflicting explicit accessible label.
        if (a.hasAttribute('aria-labelledby') ||
            (a.hasAttribute('aria-label') && a.getAttribute('aria-label') !== label)) continue;
        links.push({label, url});
    }
    return {...result, links, omitted: anchors.length - links.length};
}"""


def _link_expression(region: str, max_links: int) -> str:
    return f"({_LINKS})({json.dumps(region)}, {max_links})"


def observe_public_links(cdp, *, expected: DocumentState, region: str,
                               max_links: int) -> PublicLinks:
    """Read bounded link candidates in one explicitly authorized public region.

    Caller owns scope/lease; links remain untrusted data. Omitted includes
    unsupported, hidden, and limit-exceeding candidates. No click, URL access
    permission, pixel visibility guarantee, or automatic result selection.
    """
    if not isinstance(expected, DocumentState):
        raise ValueError("expected document observation required")
    require_web_url(expected.url)
    if type(region) is not str or region not in ("main", "article"):
        raise ValueError("unsupported source region")
    if type(max_links) is not int or not 1 <= max_links <= 100:
        raise ValueError("invalid link candidate limit")
    document, value = _observe(cdp, _link_expression(region, max_links), expected=expected)
    raw = value.get("links")
    if type(raw) is not list or len(raw) > max_links:
        raise ValueError("source link region unavailable")
    if any(type(item) is not dict or item.keys() != {"label", "url"} for item in raw):
        raise ValueError("invalid native link candidate")
    return PublicLinks(document, tuple(LinkCandidate(**item) for item in raw), value.get("omitted"))


def navigate(cdp, *, expected: DocumentState, destination: str, admit,
             wait_s: float = 5.0) -> DocumentState | None:
    """Submit a single authorized navigation and observe its exact destination.

    Only for a dedicated, caller-owned synchronous browser session. The caller
    must already authorize navigation, network/data exit, redirects/subresources
    and the tab lease through Core. URL shape is not a network access policy.
    Refused/stale requests raise before dispatch. Once admitted, any uncertain
    response returns None; never resend or infer success from the CDP response.
    Core, not this adapter, owns the durable effect and completion verdict.
    """
    if not isinstance(expected, DocumentState) or not callable(admit):
        raise ValueError("navigation target and effect admission required")
    require_web_url(destination)
    if len(destination) > 4096:
        raise ValueError("navigation destination exceeds bounds")
    if expected.url != "about:blank":
        require_web_url(expected.url)
    if type(wait_s) not in (int, float) or not 0 <= wait_s <= 30:
        raise ValueError("invalid observation wait")
    before = observe_document(cdp)
    if (before.frame_id, before.loader_id, before.url) != (
            expected.frame_id, expected.loader_id, expected.url):
        raise ValueError("navigation document changed")
    target = json.dumps((before.frame_id, before.loader_id, before.url, destination),
                        separators=(",", ":"))
    params = {"url": destination, "frameId": before.frame_id}
    if admit(target) is not True:
        raise ValueError("navigation not admitted")
    try:
        result = cdp.send("Page.navigate", params)
        if (type(result) is not dict or result.get("frameId") != before.frame_id
                or result.get("errorText") or result.get("isDownload")):
            return None
        loader = result.get("loaderId")
        if loader is None:
            if destination == before.url:
                return None
            loader = before.loader_id
        elif type(loader) is not str or not loader or loader == before.loader_id:
            return None
        deadline = monotonic() + wait_s
        while True:
            observed = observe_document(cdp)
            if observed.frame_id != before.frame_id:
                return None
            if (observed.loader_id == loader and observed.url == destination
                    and observed.ready_state in ("interactive", "complete")):
                return observed
            if (observed.loader_id not in (loader, before.loader_id)
                    or (observed.loader_id == loader and observed.url not in (before.url, destination))
                    or monotonic() >= deadline):
                return None
            sleep(min(0.05, max(0, deadline - monotonic())))
    except Exception:
        # Transport or observation failed after admission: effect may have occurred.
        return None
