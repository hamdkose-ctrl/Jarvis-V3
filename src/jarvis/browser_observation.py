"""Scoped Chromium observation and offline form input on a synchronous CDP session.

CDP session is supplied by the caller; no tab, connection, permission, lease
or task ownership is created here. Native state is not proof of a successful
user action or a platform video identity. Text reads are explicitly scoped;
existing form values are not exported. The caller owns the session thread and resource lease.
Writing an offline field requires the existing Core admission.
"""

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
from urllib.parse import urlsplit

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


def _frame(cdp):
    frame = (cdp.send("Page.getFrameTree"))["frameTree"]["frame"]
    return frame["id"], frame["loaderId"], frame["url"] + frame.get("urlFragment", "")


_DOCUMENT = """({url: location.href, ready: document.readyState})"""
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


_UNSUPPORTED_RENDER = r"""node => {
        if (node.shadowRoot || node.localName.includes('-') || node.hasAttribute('is')) return true;
        const style = getComputedStyle(node);
        // A native visibility check does not account for these paint effects.
        // Do not interpret a region requiring clipping/masking/filtering.
        if (style.clipPath !== 'none' || style.clip !== 'auto' ||
            style.maskImage !== 'none' || style.filter !== 'none') return true;
        // CSS computed serialization of fully transparent sRGB or modern colors.
        const transparent = color => /^(?:rgba\([^)]*,\s*0\s*\)|.*\/\s*0(?:%|\.0+)?\s*\))$/i.test(color);
        return transparent(style.color) || transparent(style.webkitTextFillColor);
    }"""


_PUBLIC_TEXT = """(root, limit, nodeLimit, allowFormAncestor = false) => {
    const unsafe = 'input,textarea,select,option,button,[contenteditable],iframe,object,embed,[hidden],[aria-hidden="true" i],[inert]';
    if (!(root instanceof HTMLElement) || root.closest(unsafe) ||
        (!allowFormAncestor && root.closest('form'))) return null;
    const unsupported = """ + _UNSUPPORTED_RENDER + """;
    for (let node = root.parentElement; node; node = node.parentElement) {
        if (unsupported(node)) return null;
    }
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
    let count = 0;
    for (let node = root; node; node = walker.nextNode()) {
        if (++count > nodeLimit || node.matches('form,' + unsafe) || node.isContentEditable ||
            unsupported(node) ||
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
    """Capture one explicitly scoped public region in an authorized public tab.

    Caller owns public scope and the lease. These narrow structural checks
    do not establish privacy, page truth or pixel visibility. No partial text,
    ambiguous regions, hidden descendants, or editable controls are returned.
    Unsupported content must be reported as unreadable, not silently omitted.
    """
    if not isinstance(expected, DocumentState):
        raise ValueError("expected document observation required")
    require_web_url(expected.url)
    if type(region) is not str or region not in ("main", "article", "blockquote.abstract", "div.dateline"):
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
    region: str
    max_links: int

    def __post_init__(self):
        if not isinstance(self.document, DocumentState):
            raise ValueError("document observation required")
        if type(self.links) is not tuple or len(self.links) > 100 or not all(
                isinstance(link, LinkCandidate) for link in self.links):
            raise ValueError("invalid link candidates")
        if type(self.omitted) is not int or self.omitted < 0:
            raise ValueError("invalid omitted link count")
        if type(self.region) is not str or self.region not in ("main", "article"):
            raise ValueError("invalid link observation region")
        if type(self.max_links) is not int or not 1 <= self.max_links <= 100 or len(self.links) > self.max_links:
            raise ValueError("invalid link observation limit")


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
    return PublicLinks(document, tuple(LinkCandidate(**item) for item in raw), value.get("omitted"),
                       region, max_links)


def _bind_native(cdp, expected, expression):
    identity = expected.frame_id, expected.loader_id, expected.url
    if _frame(cdp) != identity:
        raise ValueError("native document changed")
    world = cdp.send("Page.createIsolatedWorld", {
        "frameId": expected.frame_id, "worldName": "jarvis-native-observation"})
    bound = cdp.send("Runtime.evaluate", {
        "expression": expression, "contextId": world["executionContextId"],
        "returnByValue": False})
    if "exceptionDetails" in bound:
        raise ValueError("native binding failed")
    object_id = bound["result"].get("objectId")
    require_text(object_id, "native binding")

    return identity, object_id


def _release_native(cdp, object_id):
    try:
        cdp.send("Runtime.releaseObject", {"objectId": object_id})
    except Exception:
        # A destroyed context or disconnected session may already own cleanup.
        pass


@dataclass(frozen=True, slots=True)
class FormField:
    """Public metadata for one explicitly labelled text field, never its value."""

    form_id: str = field(repr=False)
    field_id: str = field(repr=False)
    name: str = field(repr=False)
    label: str = field(repr=False)
    kind: str
    action: str = field(repr=False)
    method: str

    def __post_init__(self):
        for name in ("form_id", "field_id", "name", "label"):
            value = getattr(self, name)
            require_text(value, name)
            if len(value) > 500:
                raise ValueError("field metadata exceeds bounds")
        require_web_url(self.action)
        if len(self.action) > 4096 or self.kind not in ("text", "search", "textarea") or self.method not in ("get", "post"):
            raise ValueError("unsupported form field")


_FORM_META = """(f, e) => {
    if (!(f instanceof HTMLFormElement) || !f.id || f.id.length > 500 ||
        document.querySelectorAll('#' + CSS.escape(f.id)).length !== 1 ||
        document.getElementById(f.id) !== f || !f.isConnected || !e.isConnected || e.form !== f || !e.name ||
        document.designMode === 'on' || e.matches(':disabled') || e.readOnly ||
        e.closest('[hidden],[inert],[aria-hidden="true" i],[contenteditable]') ||
        !e.checkVisibility({opacityProperty:true, visibilityProperty:true,
                           contentVisibilityAuto:true})) return null;
    const unsupported = """ + _UNSUPPORTED_RENDER + """;
    for (let node = e; node; node = node.parentElement) {
        if (unsupported(node)) return null;
    }
    const kind = e instanceof HTMLTextAreaElement ? 'textarea' :
        e instanceof HTMLInputElement ? e.type : '';
    if (!['text','search','textarea'].includes(kind)) return null;
    if (e.hasAttribute('autocomplete') && !['off','on'].includes(e.autocomplete)) return null;
    if (Array.from(f.elements).filter(x => x.name === e.name).length !== 1) return null;
    if (!e.labels || e.labels.length !== 1 || !e.id || e.id.length > 500 ||
        document.querySelectorAll('#' + CSS.escape(e.id)).length !== 1 ||
        e.labels[0].htmlFor !== e.id || e.labels[0].control !== e) return null;
    const safeText = """ + _PUBLIC_TEXT + """;
    const label = safeText(e.labels[0], 500, 100, true);
    if (label === null || e.hasAttribute('aria-labelledby') ||
        (e.hasAttribute('aria-label') && e.getAttribute('aria-label') !== label.trim())) return null;
    const action = new URL(f.action);
    if (!['http:', 'https:'].includes(action.protocol) || action.username || action.password ||
        !['get','post'].includes(f.method) || f.action.length > 4096 || e.name.length > 500) return null;
    return {form_id:f.id, field_id:e.id, name:e.name, label:label.trim(), kind, action:f.action, method:f.method};
}"""

_FORM_FIELDS = """id => {
    const result = {url:location.href, ready:document.readyState};
    const f = document.getElementById(id);
    if (!(f instanceof HTMLFormElement) || f.elements.length > 100) return result;
    const meta = """ + _FORM_META + """;
    const fields = Array.from(f.elements).map(e => meta(f,e)).filter(x => x !== null);
    return {...result, fields};
}"""


def observe_form_fields(cdp, *, expected: DocumentState, form_id: str) -> tuple[FormField, ...]:
    """Inspect a caller-authorized form; no input values or submission."""
    if not isinstance(expected, DocumentState):
        raise ValueError("expected document required")
    require_web_url(expected.url)
    require_text(form_id, "form id")
    if len(form_id) > 500:
        raise ValueError("form id exceeds bounds")
    _, value = _observe(cdp, f"({_FORM_FIELDS})({json.dumps(form_id)})", expected=expected)
    raw = value.get("fields")
    if type(raw) is not list or len(raw) > 100:
        raise ValueError("form unavailable")
    keys = {"form_id", "field_id", "name", "label", "kind", "action", "method"}
    if any(type(item) is not dict or item.keys() != keys or item["form_id"] != form_id for item in raw):
        raise ValueError("invalid native form metadata")
    fields = tuple(FormField(**item) for item in raw)
    if (len({item.name for item in fields}) != len(fields)
            or len({item.field_id for item in fields}) != len(fields)):
        raise ValueError("ambiguous native form metadata")
    return fields


_FORM_BIND = """wanted => {
    const f = document.getElementById(wanted.form_id);
    if (!(f instanceof HTMLFormElement) || f.elements.length > 100) return null;
    const meta = """ + _FORM_META + """;
    const matches = Array.from(f.elements).filter(e => {
        const state = meta(f,e);
        return state && Object.keys(wanted).every(k => state[k] === wanted[k]);
    });
    return matches.length === 1 ? {f, e:matches[0], wanted, url:location.href} : null;
}"""

_FORM_CALL = """function(operation, text) {
    const {f, e, wanted, url} = this;
    const meta = """ + _FORM_META + """;
    const valid = () => {
        const state = meta(f,e);
        return location.href === url && state && Object.keys(wanted).every(k => state[k] === wanted[k]);
    };
    if (!valid()) return false;
    if (operation === 'inspect') return e.maxLength < 0 || text <= e.maxLength;
    if (e.maxLength >= 0 && text.length > e.maxLength) return false;
    if (operation === 'fill') {
        e.value = text;
        e.dispatchEvent(new Event('input', {bubbles:true}));
    } else if (operation !== 'verify') return false;
    return Boolean(valid() && e.value === text);
}"""


def fill_form_field(cdp, *, expected: DocumentState, selected: FormField, text: str, admit) -> bool | None:
    """Fill one observed text field, not submit a form.

    Caller must authorize the actual form/field, text, network effects of page
    event handlers and exclusive browser lease. Text is never returned or
    logged here. Unsupported fields fail closed; native input events may
    trigger page handlers, so this is not a guarantee against data exit.
    The effect target binds the exact field ID and a digest of the input;
    the caller must still authorize the actual payload and its provenance.
    None after admission means unconfirmed; never retry or retarget a node.
    """
    if not isinstance(expected, DocumentState) or not isinstance(selected, FormField) or not callable(admit):
        raise ValueError("form target and effect admission required")
    require_web_url(expected.url)
    if type(text) is not str or len(text) > 4000 or any((ord(ch) < 32 and ch != '\n') or ord(ch) == 127 for ch in text):
        raise ValueError("unsupported form input")
    if selected.kind != "textarea" and '\n' in text:
        raise ValueError("multiline input requires textarea")
    length = len(text.encode("utf-16-le")) // 2
    # Bind the exact input to the effect identity without including raw input.
    # This is not a substitute for Core validating its provenance/data exit.
    input_digest = sha256(text.encode("utf-8")).hexdigest()
    wanted = asdict(selected)
    identity, object_id = _bind_native(cdp, expected, f"({_FORM_BIND})({json.dumps(wanted)})")

    def params(operation):
        return {"objectId": object_id, "functionDeclaration": _FORM_CALL,
                "arguments": [{"value": operation}, {"value": length if operation == "inspect" else text}],
                "returnByValue": True}

    def valid(response):
        return ("exceptionDetails" not in response and _frame(cdp) == identity
                and response["result"].get("value") is True)

    try:
        if not valid(cdp.send("Runtime.callFunctionOn", params("inspect"))):
            raise ValueError("form field no longer valid")
        command = params("fill")
        target = json.dumps((*identity, object_id, wanted, input_digest),
                            sort_keys=True, separators=(",", ":"))
        if admit(target) is not True:
            raise ValueError("form effect not admitted")
        try:
            if not valid(cdp.send("Runtime.callFunctionOn", command)):
                return None
            return True if valid(cdp.send("Runtime.callFunctionOn", params("verify"))) else None
        except Exception:
            return None
    finally:
        _release_native(cdp, object_id)


# Only support the ordinary, single-field GET search case. Never submit the
# page's current FormData or invoke arbitrary submit handlers.
@dataclass(frozen=True, slots=True)
class TabCandidate:
    """One page in an explicitly supplied browser context, not tab authority."""

    context_id: str = field(repr=False)
    target_id: str = field(repr=False)
    title: str = field(repr=False)
    url: str = field(repr=False)

    def __post_init__(self):
        require_text(self.context_id, "browser context")
        require_text(self.target_id, "browser target")
        if type(self.title) is not str or len(self.title) > 500:
            raise ValueError("unsupported tab title")
        if self.url != "about:blank":
            require_web_url(self.url)
        if len(self.url) > 4096:
            raise ValueError("unsupported tab URL")


def _tab_candidate(raw, context_id):
    if (type(raw) is not dict or raw.get("type") != "page"
            or raw.get("browserContextId") != context_id):
        return None
    try:
        return TabCandidate(context_id, raw.get("targetId"), raw.get("title"), raw.get("url"))
    except ValueError:
        return None


def observe_tabs(browser_cdp, *, context_id: str) -> tuple[TabCandidate, ...]:
    """Enumerate supported pages of a trusted, already authorized context only.

    The browser-level session is owned by the caller; no context or connection
    is created. Unsupported pages are omitted, never selected by title alone.
    Titles and URLs may still be private; the caller owns data-exit policy.
    """
    require_text(context_id, "browser context")
    raw = browser_cdp.send("Target.getTargets").get("targetInfos")
    if type(raw) is not list:
        raise ValueError("browser targets unavailable")
    tabs = tuple(tab for item in raw if (tab := _tab_candidate(item, context_id)) is not None)
    if len(tabs) > 100 or len({tab.target_id for tab in tabs}) != len(tabs):
        raise ValueError("ambiguous or oversized tab observation")
    return tabs


def bind_tab(cdp, *, context_id: str, selected: TabCandidate) -> DocumentState:
    """Verify the caller-owned page session matches the selected observed tab.

    The context must come from the trusted caller, not the model. The caller
    must retain the exclusive tab lease and use this same session for the
    subsequent document-bound operation. No connection, switch or lease grant.
    """
    require_text(context_id, "browser context")
    if not isinstance(selected, TabCandidate) or selected.context_id != context_id:
        raise ValueError("selected tab outside browser context")

    def current():
        return _tab_candidate(cdp.send("Target.getTargetInfo").get("targetInfo"), context_id)

    if current() != selected:
        raise ValueError("selected tab no longer matches page session")
    document = observe_document(cdp)
    if document.url != selected.url or current() != selected:
        raise ValueError("selected tab changed during binding")
    return document
