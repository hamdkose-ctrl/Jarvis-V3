"""Own one isolated Chromium context for the first read-only browser slice.

The caller never receives a CDP transport or a mutable Playwright page. No
personal profile, existing debug port, or mutable page effect. A verified
public snapshot is rendered offline; Chrome itself never connects to the site.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPException, HTTPSConnection
import json
import re
import socket
import ssl
from threading import Lock, current_thread
from time import monotonic
from urllib.parse import quote, urlencode, urlsplit

from jarvis.web.browser_observation import (
    bind_tab, fill_form_field, observe_document, observe_form_fields, observe_public_links,
    observe_public_region, observe_tabs,
)
from jarvis.capability import ArgumentSpec, Capability, CapabilityHub, EffectKind, Support, ValueKind
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.core import Instruction, effect_target
from jarvis.datapolicy import contains_secret
from jarvis.decision import ActionProposal
from jarvis.request import ContextReference, RequestSource
from jarvis.public_network import resolve_public_address
from jarvis.web.research_sources import collect_sources, decode_sources
from jarvis.runtime import EffectState, ResultStatus, RuntimeProblem, WorkerResult
from jarvis.web.web_evidence import PageObservation, bind_excerpt, is_archive_abstract_url, valid_public_query
from jarvis.web.youtube import (
    MEDIA_OPERATIONS, YOUTUBE_SITE, OwnedYouTubeWindow, read_video_identity,
    valid_title as _valid_video_title, video_id,
)


_BROWSER_OWNER = Lock()
_MAX_BYTES = 64 * 1024
_MAX_RESEARCH_ARCHIVE_BYTES = 256 * 1024
_MAX_QUOTE = 320
_SEARCH_HOST = "tr.wikipedia.org"
_SEARCH_SITE = f"https://{_SEARCH_HOST}/"
_SEARCH_LIMIT = 5
_SEARCH_LIFETIME_S = 180
_WIKI_AGENT = "JarvisV3/0.1 (desktop public search)"


def _playwright():
    # The rest of Jarvis does not require a browser installation.
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise OSError("Optional local browser support is unavailable") from exc
    return sync_playwright()


class _OwnedPage:
    def __init__(self, page, cdp, source_url):
        self._source_url = source_url
        self._page = page
        self._cdp = cdp
        self._owner = current_thread()
        self._live = True

    def _invalidate(self):
        self._live = False

    def document(self):
        """Read the live document identity on the owning thread only."""
        self._require_live()
        return observe_document(self._cdp)

    def _public_document(self):
        document = self.document()
        if self._source_url is None or document.url != self._source_url or document.ready_state != "complete":
            raise ValueError("public document identity unverified")
        return document

    def public_link(self, label):
        document = self._public_document()
        try:
            observed = observe_public_links(self._cdp, expected=document, region="main", max_links=100)
        except ValueError:
            observed = observe_public_links(self._cdp, expected=document, region="article", max_links=100)
        if len(observed.links) == observed.max_links and observed.omitted:
            raise ValueError("link list incomplete")
        matches = tuple(link.url for link in observed.links if link.label == label)
        if len(matches) != 1:
            raise ValueError("requested label missing or ambiguous")
        _public_url_parts(matches[0])
        return matches[0]

    def fill_public_form(self, form_id, label, text, may_apply):
        """Fill one field in this offline snapshot. Never submit or retain it."""
        document = self._public_document()
        fields = observe_form_fields(self._cdp, expected=document, form_id=form_id)
        matches = tuple(field for field in fields if field.label == label)
        if len(matches) != 1:
            raise ValueError("form field missing or ambiguous")
        selected = matches[0]
        if _public_url_parts(document.url)[0] != _public_url_parts(selected.action)[0]:
            raise ValueError("foreign form destination")
        admitted = False

        def admit(binding):
            nonlocal admitted
            self._require_live()
            if admitted or not binding or may_apply(binding) is not True:
                return False
            admitted = True
            return True

        return fill_form_field(self._cdp, expected=document, selected=selected, text=text, admit=admit)

    def public_observation(self, *, include_links=False):
        document = self._public_document()
        region = "article"
        try:
            observation = observe_public_region(self._cdp, expected=document, region=region, max_chars=16_384)
        except ValueError:
            region = "main"
            observation = observe_public_region(self._cdp, expected=document, region=region, max_chars=16_384)
        if include_links:
            try:
                candidates = observe_public_links(self._cdp, expected=document, region=region, max_links=100)
            except ValueError:
                return observation
            observation = replace(observation, links=tuple(link.url for link in candidates.links))
        return observation

    def public_abstract(self):
        document = self._public_document()
        observation = observe_public_region(self._cdp, expected=document, region="blockquote.abstract", max_chars=4096)
        try:
            header = observe_public_region(self._cdp, expected=document, region="div.dateline", max_chars=256)
            return replace(observation, dateline=" ".join(header.text.split()))
        except ValueError:
            return observation

    def public_excerpt(self):
        observation = self.public_observation()
        start = len(observation.text) - len(observation.text.lstrip())
        words = tuple(re.finditer(r"\S+", observation.text[start:start + _MAX_QUOTE]))[:20]
        if not words:
            raise ValueError("no readable text")
        if (start + words[-1].end() < len(observation.text)
                and not observation.text[start + words[-1].end()].isspace()):
            words = words[:-1]
        if not words:
            raise ValueError("no complete readable text")
        end = start + words[-1].end()
        quote = observation.text[start:end]
        bind_excerpt(observation, start, end, quote)
        return quote

    def _require_live(self):
        if not self._live or current_thread() is not self._owner:
            raise OSError("Browser observation is outside its owning scope")
        if self._page.is_closed():
            raise OSError("Browser page is closed")


@contextmanager
def _open_isolated_pages(snapshots):
    """Own exactly one context and the approved snapshot-to-tab bindings."""
    with ExitStack() as resources:
        if not _BROWSER_OWNER.acquire(blocking=False):
            raise OSError("An isolated browser already has an owner")
        resources.callback(_BROWSER_OWNER.release)
        playwright = resources.enter_context(_playwright())
        browser = playwright.chromium.launch(
            channel="chrome", headless=True, chromium_sandbox=True, timeout=15_000,
            args=["--disable-background-networking"])
        resources.callback(browser.close)
        context = browser.new_context(
            offline=True, accept_downloads=False, service_workers="block", java_script_enabled=False)
        resources.callback(context.close)
        pages = {url: context.new_page() for url in snapshots}
        fulfilled = set()

        def route_snapshot(route):
            request = route.request
            url = request.url
            if (url not in snapshots or url in fulfilled or request.method != "GET"
                    or not request.is_navigation_request() or request.frame != pages[url].main_frame):
                route.abort()
                return
            fulfilled.add(url)
            route.fulfill(status=200, body=snapshots[url], headers={
                "content-type": "text/html; charset=utf-8",
                "content-security-policy": "default-src 'none'; base-uri 'none'; form-action 'none'",
            })

        context.route("**/*", route_snapshot)
        owned = {}
        for url, page in pages.items():
            if url is not None:
                page.goto(url, wait_until="load", timeout=5_000)
            cdp = context.new_cdp_session(page)
            resources.callback(cdp.detach)
            owned[url] = _OwnedPage(page, cdp, url)
            resources.callback(owned[url]._invalidate)
        browser_cdp = None
        if len(owned) > 1:
            browser_cdp = browser.new_browser_cdp_session()
            resources.callback(browser_cdp.detach)
        yield owned, browser_cdp


def _validate_snapshot(source, snapshot):
    _public_url_parts(source)
    if type(snapshot) is not bytes or not 0 < len(snapshot) <= _MAX_BYTES:
        raise ValueError("invalid public snapshot")


@contextmanager
def open_isolated_browser(*, snapshot=None, source_url=None):
    """Own offline Chrome for one blank page or one given public snapshot."""
    if (snapshot is None) != (source_url is None):
        raise ValueError("snapshot and source must be supplied together")
    if source_url is not None:
        _validate_snapshot(source_url, snapshot)
    with _open_isolated_pages({source_url: snapshot}) as (owned, _):
        yield owned[source_url]


def _selected_tab_excerpt(pages, browser_cdp, context_id, selected_url):
    tabs = observe_tabs(browser_cdp, context_id=context_id)
    if len(tabs) != len(pages) or {tab.url for tab in tabs} != set(pages) or selected_url not in pages:
        raise ValueError("browser tab list changed")
    tab = next(tab for tab in tabs if tab.url == selected_url)
    page = pages[selected_url]
    before = bind_tab(page._cdp, context_id=context_id, selected=tab)
    excerpt = page.public_excerpt()
    if bind_tab(page._cdp, context_id=context_id, selected=tab) != before:
        raise ValueError("selected tab document changed during read")
    return excerpt


def _read_public_tab(first_url, second_url, selected_url):
    if first_url == second_url or selected_url not in (first_url, second_url):
        raise ValueError("one of two distinct public tabs must be selected")
    urls = (first_url, second_url)
    destinations = [_public_url_parts(url) for url in urls]
    snapshots = {}
    for url, (host, path) in zip(urls, destinations, strict=True):
        snapshot = _fetch_public_body(host, path, media="text/html")
        _validate_snapshot(url, snapshot)
        snapshots[url] = snapshot
    with _open_isolated_pages(snapshots) as (pages, browser_cdp):
        # This session is attached to a page we just created; never accept a supplied browser context.
        target = pages[first_url]._cdp.send("Target.getTargetInfo").get("targetInfo")
        if type(target) is not dict or target.get("type") != "page" or target.get("url") != first_url:
            raise ValueError("isolated browser context unavailable")
        return _selected_tab_excerpt(pages, browser_cdp, target.get("browserContextId"), selected_url)


BROWSER_CHECK = Capability(
    "web.check_isolated_browser", "web", "web",
    "Test the isolated offline Chrome session only when requested; does not open a website",
    Support.SUPPORTED, (), ValueKind.BOOLEAN, EffectKind.READ_ONLY,
)


BROWSER_READ = Capability(
    "web.read_public_page", "web", "web",
    "Read public HTTPS HTML for one exact URL explicitly typed in the current request.",
    Support.SUPPORTED, (ArgumentSpec("url", ValueKind.TEXT),), ValueKind.TEXT, EffectKind.READ_ONLY,
)
BROWSER_LINK = Capability(
    "web.find_public_link", "web", "web",
    "Show, without opening, one link with the exact double-quoted label and exact HTTPS source URL in the request.",
    Support.SUPPORTED, (ArgumentSpec("url", ValueKind.TEXT), ArgumentSpec("label", ValueKind.TEXT)),
    ValueKind.TEXT, EffectKind.READ_ONLY,
)
BROWSER_READ_LINK = Capability(
    "web.read_public_link", "web", "web",
    "Only when explicitly asked to open/read the link: read one observed same-site link "
    "with the exact double-quoted label and source HTTPS URL in the request.",
    Support.SUPPORTED, BROWSER_LINK.arguments, ValueKind.TEXT, EffectKind.READ_ONLY,
)
BROWSER_SEARCH = Capability(
    "web.search_turkish_wikipedia", "web", "web",
    "Search only when the written request explicitly contains https://tr.wikipedia.org/ "
    "and the exact public search query in double quotes; list results without opening them.",
    Support.SUPPORTED, (ArgumentSpec("url", ValueKind.TEXT), ArgumentSpec("query", ValueKind.TEXT)),
    ValueKind.TEXT, EffectKind.READ_ONLY,
)
BROWSER_SEARCH_RESULT = Capability(
    "web.read_turkish_wikipedia_result", "web", "web",
    "Read a result from the latest local Turkish Wikipedia search only when the user "
    "explicitly asks to read/open its exact double-quoted title. This is a new direct read, not a goal continuation.",
    Support.SUPPORTED, (ArgumentSpec("title", ValueKind.TEXT),), ValueKind.TEXT, EffectKind.READ_ONLY,
)
BROWSER_FORM_DRAFT = Capability(
    "web.fill_offline_public_form", "web", "web",
    "Only when asked to fill a local, offline copy without submitting: use the exact public page URL "
    'and three double-quoted values in order: "form HTML ID" "visible field label" "draft text". '
    "No credentials, hidden fields, live account or submission.",
    Support.SUPPORTED, tuple(ArgumentSpec(name, ValueKind.TEXT) for name in ("url", "form", "label", "text")),
    ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE,
)
BROWSER_TAB_READ = Capability(
    "web.read_selected_public_tab", "web", "web",
    "Open two explicitly typed different public HTTPS URLs in one isolated offline browser, "
    "and read only the URL explicitly selected in double quotes in that request.",
    Support.SUPPORTED, tuple(ArgumentSpec(name, ValueKind.TEXT) for name in ("first", "second", "selected")),
    ValueKind.TEXT, EffectKind.READ_ONLY,
)
YOUTUBE_IDENTIFY = Capability(
    "web.identify_youtube_video", "web", "web",
    "Verify the title/identity of one exact written public YouTube video URL, "
    "only when asked to identify or check it; never plays a video.",
    Support.SUPPORTED, (ArgumentSpec("url", ValueKind.TEXT),), ValueKind.TEXT, EffectKind.READ_ONLY,
)
YOUTUBE_OPEN = Capability(
    "web.open_youtube_window", "web", "web",
    "Open exactly the typed public YouTube video in a visible isolated Chrome window when asked. "
    "This verifies the watch page, not playback. Does not control play, pause or seeking.",
    Support.SUPPORTED, YOUTUBE_IDENTIFY.arguments, ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE,
)
YOUTUBE_MEDIA = Capability(
    "web.control_youtube_video", "web", "web",
    "On the already open exact typed YouTube video, explicitly play, pause or move forward by five seconds. "
    "Use operation play, pause or forward. Does not open another window, change volume or skip ads.",
    Support.SUPPORTED, (ArgumentSpec("url", ValueKind.TEXT), ArgumentSpec("operation", ValueKind.TEXT)),
    ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE,
)
YOUTUBE_SEARCH = Capability(
    "web.open_youtube_search", "web", "web",
    "Open visible native YouTube search results without selecting or playing a result. "
    "The user must type https://www.youtube.com/ and the exact public search query in double quotes.",
    Support.SUPPORTED, (ArgumentSpec("url", ValueKind.TEXT), ArgumentSpec("query", ValueKind.TEXT)),
    ValueKind.BOOLEAN, EffectKind.LOCAL_CHANGE,
)
BROWSER_RESEARCH_SOURCES = Capability(
    "web.compare_public_sources", "web", "web",
    "Read two exact, distinct public HTTPS source URLs written by the user and show exact evidence "
    "for one double-quoted topic. Do not invent missing sources, dates or agreement.",
    Support.SUPPORTED, tuple(ArgumentSpec(name, ValueKind.TEXT) for name in ("first", "second", "topic")),
    ValueKind.TEXT, EffectKind.READ_ONLY,
)
_YOUTUBE_GUARDED = (YOUTUBE_OPEN, YOUTUBE_MEDIA, YOUTUBE_SEARCH)
_BROWSER_GUARDED = (BROWSER_FORM_DRAFT, *_YOUTUBE_GUARDED)
_BROWSER_CAPABILITIES = (
    BROWSER_CHECK, BROWSER_READ, BROWSER_LINK, BROWSER_READ_LINK, BROWSER_SEARCH, BROWSER_SEARCH_RESULT,
    BROWSER_TAB_READ, BROWSER_RESEARCH_SOURCES, YOUTUBE_IDENTIFY, *_BROWSER_GUARDED,
)
YOUTUBE_EFFECT_IDS = frozenset(cap.capability_id for cap in _YOUTUBE_GUARDED)
BROWSER_GUARDED_IDS = tuple(cap.capability_id for cap in _BROWSER_GUARDED)
BROWSER_CAPABILITY_IDS = tuple(capability.capability_id for capability in _BROWSER_CAPABILITIES)


def _public_url_parts(url):
    # Deliberately narrow: an explicit canonical HTTPS DNS name and path only.
    if type(url) is not str or len(url) > 512 or not url.isascii() or contains_secret(url):
        raise ValueError("unsupported public URL")
    parsed = urlsplit(url)
    host = parsed.hostname
    if (not url.startswith("https://") or not host or parsed.netloc != host
            or not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
            or host.endswith((".local", ".localhost", ".internal", ".test", ".invalid", ".example", ".onion"))
            or not re.fullmatch(r"/[a-zA-Z0-9_./~-]*", parsed.path)
            or "//" in parsed.path or {".", ".."}.intersection(parsed.path.split("/"))
            or "?" in url or "#" in url):
        raise ValueError("unsupported public URL")
    return host, parsed.path


class _PublicHTTPS(HTTPSConnection):
    def connect(self):
        address = resolve_public_address(self.host)
        transport = socket.create_connection((address, 443), timeout=self.timeout)
        try:
            # Keep the original hostname for SNI and certificate validation.
            self.sock = ssl.create_default_context().wrap_socket(transport, server_hostname=self.host)
        except BaseException:
            transport.close()
            raise


def _quoted_literal(text, value, limit):
    return (type(value) is str and 0 < len(value) <= limit and value.strip() == value
            and '"' not in value and value.isprintable() and not contains_secret(value)
            and ('"' + value + '"') in text)


def _explicit_urls(text):
    # The closing quote delimits a literal even when prose punctuation follows.
    return frozenset(token.strip("<>()'") for token in text.replace('"', " ").split()
                     if "https://" in token)


def _exact_explicit_urls(text, urls):
    # Match the full literal inventory; do not let the proposed target pick
    # a subset. Count adjacent, unsupported and repeated URL starts too.
    return (len(re.findall(r"https?://", text, flags=re.IGNORECASE)) == len(urls)
            and len(set(urls)) == len(urls)
            and _explicit_urls(text) == set(urls))


def _single_explicit_url(text, url):
    return _exact_explicit_urls(text, (url,))


def _quoted_fields_match(text, values, limits):
    parts = text.split('"')
    return (len(parts) == 2 * len(values) + 1
            and tuple(parts[1::2]) == values
            and all(_quoted_literal(text, value, limit)
                    for value, limit in zip(values, limits, strict=True)))


def _tab_request(request, proposal):
    args = {arg.name: arg.value for arg in proposal.arguments}
    if len(proposal.arguments) != 3 or args.keys() != {"first", "second", "selected"}:
        return False
    first, second, selected = args["first"], args["second"], args["selected"]
    try:
        _public_url_parts(first)
        _public_url_parts(second)
    except ValueError:
        return False
    return (selected in (first, second)
            and _exact_explicit_urls(request.text, (first, second))
            and _quoted_fields_match(request.text, (selected,), (512,)))


def _allowed_proposal(request, proposal):
    if request.source is not RequestSource.TEXT:
        return False
    if proposal == ActionProposal(BROWSER_CHECK.capability_id, ()):
        return True
    if proposal is None or not request.text:
        return False
    if proposal.capability_id == YOUTUBE_SEARCH.capability_id:
        args = {arg.name: arg.value for arg in proposal.arguments}
        return (len(proposal.arguments) == 2 and args.keys() == {"url", "query"}
                and args["url"] == YOUTUBE_SITE and _single_explicit_url(request.text, YOUTUBE_SITE)
                and valid_public_query(args["query"])
                and _quoted_fields_match(request.text, (args["query"],), (100,)))
    if proposal.capability_id in (YOUTUBE_IDENTIFY.capability_id, YOUTUBE_OPEN.capability_id,
                                  YOUTUBE_MEDIA.capability_id):
        args = {arg.name: arg.value for arg in proposal.arguments}
        names = {"url", "operation"} if proposal.capability_id == YOUTUBE_MEDIA.capability_id else {"url"}
        if len(proposal.arguments) != len(names) or args.keys() != names:
            return False
        if "operation" in args and (type(args["operation"]) is not str or args["operation"] not in MEDIA_OPERATIONS):
            return False
        url = args["url"]
        try:
            video_id(url)
        except ValueError:
            return False
        return _single_explicit_url(request.text, url)
    if proposal.capability_id == BROWSER_RESEARCH_SOURCES.capability_id:
        args = {arg.name: arg.value for arg in proposal.arguments}
        if len(proposal.arguments) != 3 or args.keys() != {"first", "second", "topic"}:
            return False
        first, second = args["first"], args["second"]
        try:
            _public_url_parts(first)
            _public_url_parts(second)
        except ValueError:
            return False
        return (_exact_explicit_urls(request.text, (first, second))
                and _quoted_fields_match(request.text, (args["topic"],), (100,)))
    if proposal.capability_id == BROWSER_TAB_READ.capability_id:
        return _tab_request(request, proposal)
    if proposal.capability_id == BROWSER_SEARCH_RESULT.capability_id:
        if len(proposal.arguments) != 1 or proposal.arguments[0].name != "title":
            return False
        title = proposal.arguments[0].value
        return _quoted_fields_match(request.text, (title,), (180,))
    if proposal.capability_id == BROWSER_READ.capability_id:
        names = {"url"}
    elif proposal.capability_id in (BROWSER_LINK.capability_id, BROWSER_READ_LINK.capability_id):
        names = {"url", "label"}
    elif proposal.capability_id == BROWSER_SEARCH.capability_id:
        names = {"url", "query"}
    elif proposal.capability_id == BROWSER_FORM_DRAFT.capability_id:
        names = {"url", "form", "label", "text"}
    else:
        return False
    args = {argument.name: argument.value for argument in proposal.arguments}
    if len(proposal.arguments) != len(names) or args.keys() != names:
        return False
    if "form" in args:
        ordered = (args["form"], args["label"], args["text"])
        if not _quoted_fields_match(request.text, ordered, (80, 100, 160)):
            return False
    elif "label" in args and not _quoted_fields_match(request.text, (args["label"],), (100,)):
        return False
    url = args["url"]
    if "query" in args and (url != _SEARCH_SITE or not valid_public_query(args["query"])
                            or not _quoted_fields_match(request.text, (args["query"],), (100,))):
        return False
    try:
        _public_url_parts(url)
    except ValueError:
        return False
    return _single_explicit_url(request.text, url)


def with_browser_check(catalog, *, confirm_youtube_effect=None):
    """Add desktop-only capabilities to the existing catalog, not the plan catalog."""
    entries = tuple(CatalogEntry(c.capability_id, c.capability_id, c.summary) for c in _BROWSER_CAPABILITIES)

    def bind_input(request, proposal):
        allowed = _allowed_proposal(request, proposal)
        if proposal is not None and proposal.capability_id in YOUTUBE_EFFECT_IDS:
            # Literal targets are not operation consent. Refusal must not fall back.
            if not allowed or confirm_youtube_effect is None:
                return None
            args = {arg.name: arg.value for arg in proposal.arguments}
            if proposal.capability_id == YOUTUBE_SEARCH.capability_id:
                approved = confirm_youtube_effect(args["url"], "search", query=args["query"])
            else:
                approved = confirm_youtube_effect(args["url"], args.get("operation", "open"))
            return Instruction(request, proposal) if approved is True else None
        if allowed:
            return Instruction(request, proposal)
        return catalog.bind_input(request, proposal) if catalog.bind_input is not None else None

    return Catalog(CapabilityHub(catalog.hub.capabilities + _BROWSER_CAPABILITIES), catalog.entries + entries,
                   bind_input=bind_input)


def _fetch_public_body(host, path, *, media, user_agent=None, max_bytes=_MAX_BYTES):
    headers = {"Accept": media, "Accept-Encoding": "identity"}
    if user_agent is not None:
        headers["User-Agent"] = user_agent
    try:
        with closing(_PublicHTTPS(host, timeout=8)) as connection:
            connection.request("GET", path, headers=headers)
            with connection.getresponse() as response:
                if (response.status != 200 or response.headers.get_content_type() != media
                        or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                    raise OSError("unsupported public response")
                body = response.read(max_bytes + 1)
                if not 0 < len(body) <= max_bytes:
                    raise OSError("public response size unverified")
    except HTTPException as error:
        raise OSError("public response unavailable") from error
    return body


def _read_youtube_identity(url):
    return read_video_identity(url, _fetch_public_body)


@contextmanager
def _open_public_snapshot(url):
    """One authorized public HTTPS GET, then render without browser egress."""
    host, path = _public_url_parts(url)
    body = _fetch_public_body(host, path, media="text/html")
    with open_isolated_browser(snapshot=body, source_url=url) as browser:
        yield browser


def require_research_urls(urls):
    if type(urls) is not tuple or len(urls) != 2 or urls[0] == urls[1]:
        raise ValueError("two distinct public URLs required")
    for url in urls:
        _public_url_parts(url)


def read_public_research(urls, topic):
    require_research_urls(urls)
    return collect_sources(urls, topic, _read_research_observation)


def _read_research_observation(url):
    host, path = _public_url_parts(url)
    if path.endswith(".txt"):
        body = _fetch_public_body(host, path, media="text/plain")
        text = body.decode("utf-8")
        return PageObservation(url, sha256(body).hexdigest(), datetime.now(timezone.utc), text)
    try:
        if is_archive_abstract_url(url):
            snapshot = _fetch_public_body(host, path, media="text/html", max_bytes=_MAX_RESEARCH_ARCHIVE_BYTES)
            if type(snapshot) is not bytes or not 0 < len(snapshot) <= _MAX_RESEARCH_ARCHIVE_BYTES:
                raise ValueError("invalid archive snapshot")
            with _open_isolated_pages({url: snapshot}) as (pages, _):
                return pages[url].public_abstract()
        with _open_public_snapshot(url) as browser:
            return browser.public_observation(include_links=True)
    except _playwright_read_errors() as error:
        raise OSError("Public browser observation unavailable") from error


def _playwright_read_errors():
    try:
        from playwright.sync_api import Error
    except ImportError:
        return ()
    return (Error,)


def _search_rows(rows):
    if type(rows) is not list or len(rows) > _SEARCH_LIMIT:
        raise ValueError("invalid search result list")
    seen = set()
    ids = set()
    for row in rows:
        if type(row) is not list or len(row) != 3:
            raise ValueError("invalid search row")
        title, key, page_id = row
        if (type(title) is not str or not 0 < len(title) <= 180 or not title.isprintable()
                or title != title.strip() or any(ch in title for ch in "<>") or contains_secret(title)
                or type(key) is not str or not 0 < len(key) <= 180 or not key.isprintable()
                or key in (".", "..") or any(ch in key for ch in "/\\:%?#<>")
                or key != key.strip() or contains_secret(key) or key in seen
                or type(page_id) is not int or not 0 < page_id <= 2**53 - 1 or page_id in ids):
            raise ValueError("unverified search row")
        seen.add(key)
        ids.add(page_id)
    return rows


def _search_turkish_wikipedia(query):
    if not valid_public_query(query):
        raise ValueError("unsupported public search query")
    path = "/w/rest.php/v1/search/page?" + urlencode({"q": query, "limit": _SEARCH_LIMIT})
    payload = _wiki_json(path)
    if type(payload) is not dict or type(payload.get("pages")) is not list:
        raise ValueError("search results unavailable")
    pages = payload["pages"]
    if len(pages) > _SEARCH_LIMIT or any(type(page) is not dict for page in pages):
        raise ValueError("invalid search response")
    rows = _search_rows([[page.get("title"), page.get("key"), page.get("id")] for page in pages])
    # Excerpts, arbitrary URLs and other untrusted response data never leave this adapter.
    return json.dumps(rows, ensure_ascii=False, separators=(",", ":"))


def _decode_search_rows(value):
    if type(value) is not str or len(value) > 4_000:
        raise ValueError("unverified search result")
    try:
        return _search_rows(json.loads(value))
    except RecursionError as error:
        raise ValueError("invalid search result encoding") from error


def render_public_search(value):
    rows = _decode_search_rows(value)
    return tuple(f"{title} - {_wiki_page_url(key)}" for title, key, _ in rows)


def _wiki_page_url(key):
    return _SEARCH_SITE + "wiki/" + quote(key, safe="")


def _wiki_json(path):
    body = _fetch_public_body(_SEARCH_HOST, path, media="application/json", user_agent=_WIKI_AGENT)
    try:
        return json.loads(body)
    except RecursionError as error:
        raise ValueError("invalid wiki response") from error


def _read_wiki_result(key, page_id):
    """Read only the verified search row, by ID, without following a redirect."""
    path = "/w/api.php?" + urlencode(dict(action="query", prop="extracts", pageids=page_id,
                                           exintro=1, explaintext=1, exchars=_MAX_QUOTE,
                                           format="json", formatversion=2))
    payload = _wiki_json(path)
    query = payload.get("query") if type(payload) is dict else None
    pages = query.get("pages") if type(query) is dict else None
    if type(pages) is not list or len(pages) != 1 or type(pages[0]) is not dict:
        raise ValueError("wiki page unverified")
    page = pages[0]
    title, extract = page.get("title"), page.get("extract")
    if (type(page.get("pageid")) is not int or page["pageid"] != page_id or page.get("ns") != 0
            or "missing" in page or "invalid" in page or type(title) is not str
            or title.replace(" ", "_") != key or type(extract) is not str):
        raise ValueError("wiki page identity changed")
    words = extract.split()[:20]
    while words and len(" ".join(words)) > _MAX_QUOTE:
        words.pop()
    excerpt = " ".join(words)
    if not _valid_excerpt(excerpt) or not excerpt.isprintable():
        raise ValueError("wiki excerpt unverified")
    return _wiki_page_url(key) + "\n" + excerpt


def _read_public_excerpt(url):
    with _open_public_snapshot(url) as browser:
        return browser.public_excerpt()


def _same_public_site(source, destination):
    return (source != destination
            and _public_url_parts(source)[0] == _public_url_parts(destination)[0])


def _read_linked_excerpt(source, label):
    """Resolve only the selected link, then read its exact public destination."""
    with _open_public_snapshot(source) as browser:
        destination = browser.public_link(label)
    if not _same_public_site(source, destination):
        raise ValueError("same-site link required")
    return destination, _read_public_excerpt(destination)


def _valid_linked_excerpt(source, value):
    if type(value) is not str:
        return False
    destination, separator, excerpt = value.partition("\n")
    if not separator or not _valid_excerpt(excerpt):
        return False
    try:
        return _same_public_site(source, destination)
    except ValueError:
        return False


def _valid_link(value):
    try:
        _public_url_parts(value)
    except ValueError:
        return False
    return True


def _valid_excerpt(value):
    return (type(value) is str and bool(value.strip()) and len(value) <= _MAX_QUOTE
            and len(value.split()) <= 20 and not contains_secret(value))


def _evidence(correlation, proposal, value):
    data = repr((correlation.attempt_id, proposal.capability_id, proposal.arguments, value))
    return (ContextReference("browser_observation", sha256(data.encode()).hexdigest()),)


class BrowserWorker:
    """Run one authorized desktop read through Core's existing dispatch."""

    def __init__(self):
        self._youtube_window = OwnedYouTubeWindow(_playwright)
        self._youtube_executor = None
        self._search_lock = Lock()
        self._search_offer = None

    @staticmethod
    def _request_scope(request):
        return request.profile_id, request.owner_id, request.session_id

    def clear_search_results(self):
        with self._search_lock:
            self._search_offer = None

    def offer_search_results(self, request, value):
        """Only the verified desktop receipt may populate the local, short-lived list."""
        rows = _decode_search_rows(value)
        with self._search_lock:
            self._search_offer = (self._request_scope(request), monotonic() + _SEARCH_LIFETIME_S, rows)

    def _take_search_choice(self, request, title):
        with self._search_lock:
            offer = self._search_offer
            if offer is None or offer[0] != self._request_scope(request) or monotonic() >= offer[1]:
                raise ValueError("no current search result list")
            matches = [(key, page_id) for name, key, page_id in offer[2] if name == title]
            if len(matches) != 1:
                raise ValueError("search result title missing or ambiguous")
            self._search_offer = None
            return matches[0]

    async def run(self, authorization, *, correlation):
        return await asyncio.to_thread(self._read, authorization, correlation)

    async def run_guarded(self, authorization, admit):
        if (authorization.capability not in _BROWSER_GUARDED
                or authorization.correlation is None or not callable(admit)):
            raise ValueError("guarded browser authorization required")
        if authorization.capability in _YOUTUBE_GUARDED:
            if self._youtube_executor is None:
                self._youtube_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="jarvis-youtube")
            return await asyncio.get_running_loop().run_in_executor(
                self._youtube_executor, self._read, authorization, authorization.correlation, admit)
        return await asyncio.to_thread(self._read, authorization, authorization.correlation, admit)

    def close(self):
        if self._youtube_executor is not None:
            executor, self._youtube_executor = self._youtube_executor, None
            try:
                executor.submit(self._youtube_window.close).result()
            finally:
                executor.shutdown()

    def _read(self, authorization, correlation, admit=None):
        proposal = authorization.proposal

        def failure():
            return WorkerResult(correlation, proposal.capability_id, ResultStatus.FAILED, EffectState.NONE,
                                problem=RuntimeProblem("browser_read_unverified"),
                                arguments=proposal.arguments)

        guarded = authorization.capability in _BROWSER_GUARDED
        if (authorization.capability not in _BROWSER_CAPABILITIES
                or (guarded and (authorization.correlation != correlation or not callable(admit)))
                or (not guarded and authorization.correlation is not None)
                or not _allowed_proposal(authorization.request, proposal)):
            return failure()
        effect = EffectState.NONE
        target_evidence = ()
        try:
            if guarded:
                args = {arg.name: arg.value for arg in proposal.arguments}

                def record_target(target):
                    nonlocal target_evidence
                    if target_evidence or admit(target) is not True:
                        return False
                    target_evidence = (effect_target(proposal, target),)
                    return True

                if authorization.capability == YOUTUBE_OPEN:
                    value = self._youtube_window.show(args["url"], record_target)
                elif authorization.capability == YOUTUBE_MEDIA:
                    value = self._youtube_window.control(args["url"], args["operation"], record_target)
                elif authorization.capability == YOUTUBE_SEARCH:
                    value = self._youtube_window.search(args["query"], record_target)
                else:
                    with _open_public_snapshot(args["url"]) as browser:
                        value = browser.fill_public_form(args["form"], args["label"], args["text"], record_target)
                if value is None:
                    return WorkerResult(correlation, proposal.capability_id, ResultStatus.UNKNOWN, EffectState.UNKNOWN,
                                        problem=RuntimeProblem("browser_effect_unverified"), arguments=proposal.arguments)
                if value is not True or not target_evidence:
                    return failure()
                effect = EffectState.CONFIRMED
            elif authorization.capability == BROWSER_READ:
                value = _read_public_excerpt(proposal.arguments[0].value)
                if not _valid_excerpt(value):
                    return failure()
            elif authorization.capability == BROWSER_LINK:
                args = {argument.name: argument.value for argument in proposal.arguments}
                with _open_public_snapshot(args["url"]) as browser:
                    value = browser.public_link(args["label"])
            elif authorization.capability == YOUTUBE_IDENTIFY:
                value = _read_youtube_identity(proposal.arguments[0].value)
            elif authorization.capability == BROWSER_RESEARCH_SOURCES:
                args = {arg.name: arg.value for arg in proposal.arguments}
                rows = read_public_research((args["first"], args["second"]), args["topic"])
                value = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
            elif authorization.capability == BROWSER_TAB_READ:
                args = {arg.name: arg.value for arg in proposal.arguments}
                value = _read_public_tab(args["first"], args["second"], args["selected"])
                if not _valid_excerpt(value):
                    return failure()
            elif authorization.capability == BROWSER_SEARCH:
                args = {arg.name: arg.value for arg in proposal.arguments}
                value = _search_turkish_wikipedia(args["query"])
            elif authorization.capability == BROWSER_SEARCH_RESULT:
                key, page_id = self._take_search_choice(authorization.request, proposal.arguments[0].value)
                value = _read_wiki_result(key, page_id)
            elif authorization.capability == BROWSER_READ_LINK:
                args = {arg.name: arg.value for arg in proposal.arguments}
                destination, excerpt = _read_linked_excerpt(args["url"], args["label"])
                if not _valid_excerpt(excerpt):
                    return failure()
                value = destination + "\n" + excerpt
            else:
                with open_isolated_browser() as browser:
                    document = browser.document()
                    value = document.url == "about:blank" and document.ready_state == "complete"
                if not value:
                    return failure()
        except (OSError, ValueError):
            return failure()
        return WorkerResult(correlation, proposal.capability_id, ResultStatus.SUCCEEDED, effect,
                            value=value, evidence=_evidence(correlation, proposal, value) + target_evidence,
                            arguments=proposal.arguments)

    @staticmethod
    def verify(authorization, result):
        effect = EffectState.NONE
        if authorization.capability in _BROWSER_GUARDED:
            effect = EffectState.CONFIRMED
            value_ok = result.value is True
        elif authorization.capability == YOUTUBE_IDENTIFY:
            value_ok = _valid_video_title(result.value)
        elif authorization.capability in (BROWSER_READ, BROWSER_TAB_READ):
            value_ok = _valid_excerpt(result.value)
        elif authorization.capability == BROWSER_LINK:
            value_ok = _valid_link(result.value)
        elif authorization.capability == BROWSER_RESEARCH_SOURCES:
            args = {arg.name: arg.value for arg in authorization.proposal.arguments}
            try:
                decode_sources(result.value, (args["first"], args["second"]))
            except ValueError:
                return False
            value_ok = True
        elif authorization.capability == BROWSER_SEARCH:
            try:
                _decode_search_rows(result.value)
            except ValueError:
                return False
            value_ok = True
        elif authorization.capability == BROWSER_SEARCH_RESULT:
            if type(result.value) is not str:
                return False
            url, separator, excerpt = result.value.partition("\n")
            value_ok = (bool(separator) and url.startswith(_SEARCH_SITE + "wiki/")
                        and _valid_excerpt(excerpt))
        elif authorization.capability == BROWSER_READ_LINK:
            args = {arg.name: arg.value for arg in authorization.proposal.arguments}
            value_ok = _valid_linked_excerpt(args.get("url"), result.value)
        else:
            value_ok = authorization.capability == BROWSER_CHECK and result.value is True
        observed = _evidence(result.correlation, authorization.proposal, result.value)
        evidence_ok = result.evidence == observed
        if effect is EffectState.CONFIRMED:
            evidence_ok = (len(result.evidence) == 2 and result.evidence[:1] == observed
                           and result.evidence[1].kind == "effect_target")
        return value_ok and result.effect is effect and evidence_ok
