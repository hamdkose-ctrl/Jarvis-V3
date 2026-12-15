"""14: browser observation and research evidence helpers, not an execution authority.

The caller must already own an authorized page. Nothing here starts a browser,
navigates, submits forms, controls a player, schedules work or trusts page text.
The production Core/Worker and Scheduler integration is deliberately separate.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from math import isfinite
from urllib.parse import parse_qs, urlsplit
import re


MAX_TEXT = 50_000
MAX_TITLE = 512
MAX_LINKS = 100
MAX_FIELDS = 100
MAX_URL = 4096
_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}\Z")
# Fixed read-only code, never supplied by the page or model. Selected region,
# not a claim that the entire document (or linked sources) has been read.
_READ = r"""() => {
    // Conservative DOM observation, not a pixel visibility or security proof.
    const concealed = el => {
        const css = getComputedStyle(el);
        return el.matches('[hidden], [inert], [aria-hidden="true"]') ||
            css.display === 'none' || css.visibility !== 'visible' ||
            Number(css.opacity) === 0 || css.contentVisibility === 'hidden' ||
            css.clipPath !== 'none' || css.clip !== 'auto' ||
            css.maskImage !== 'none' || css.filter !== 'none';
    };
    const excluded = el => el.isContentEditable ||
        el.matches('input, textarea, select, option, datalist, script, style, template, noscript, svg title, svg desc, svg defs');
    const allowed = (el, field = false, button = false) => {
        for (let node = el; node; node = node.parentElement) {
            if (concealed(node) || (excluded(node) && !(field && node === el &&
                    node.matches('input, textarea, select')))) return false;
            if (node.matches('button') && !button) return false;
            if (node.matches('details:not([open])') && node !== el) {
                const summary = Array.from(node.children).find(child => child.tagName === 'SUMMARY');
                if (!summary || !summary.contains(el)) return false;
            }
        }
        return true;
    };
    const rendered = (rects, el) => {
        const nonempty = [...rects].filter(r => r.width > 0 && r.height > 0);
        return nonempty.length > 0 && nonempty.every(rect => {
            for (let node = el; node; node = node.parentElement) {
                const css = getComputedStyle(node);
                const bounds = node.getBoundingClientRect();
                if (['hidden', 'clip'].includes(css.overflowX) &&
                    (rect.left < bounds.left || rect.right > bounds.right)) return false;
                if (['hidden', 'clip'].includes(css.overflowY) &&
                    (rect.top < bounds.top || rect.bottom > bounds.bottom)) return false;
            }
            return true;
        });
    };
    const visible = (el, field = false, button = false) =>
        allowed(el, field, button) && rendered(el.getClientRects(), el.parentElement);
    const transparent = color => color === 'transparent' ||
        (/^(?:rgba|hsla)\(/.test(color) && /,\s*0(?:\.0+)?%?\s*\)$/.test(color)) ||
        /\/\s*0(?:\.0+)?%?\s*\)$/.test(color);
    const unpaintedText = el => {
        const css = getComputedStyle(el);
        let foreground = css.webkitTextFillColor || css.color;
        if (el.namespaceURI === 'http://www.w3.org/2000/svg') {
            if (Number(css.fillOpacity) === 0 || css.fill === 'none' || transparent(css.fill)) return true;
            foreground = css.fill;
        }
        if (transparent(foreground) || parseFloat(css.fontSize) === 0) return true;
        for (let node = el; node; node = node.parentElement) {
            const bg = getComputedStyle(node);
            if (bg.backgroundImage !== 'none') return false;
            if (!transparent(bg.backgroundColor)) return foreground === bg.backgroundColor;
        }
        return foreground === 'rgb(255, 255, 255)' &&
            getComputedStyle(document.documentElement).colorScheme === 'normal';
    };
    // Use DOM text plus rendered geometry. Adjacent inline fragments that are
    // visually contiguous can form one token; gaps and excluded content cannot.
    // This is normalized observation, not a verbatim HTML or pixel transcript.
    const textOf = (root, limit, allowButton = false) => {
        let text = '', previous = null, pendingSpace = false;
        const append = value => { text += value.slice(0, Math.max(0, limit + 1 - text.length)); };
        const boundary = () => { previous = null; pendingSpace = true; };
        const blockBoundary = () => {
            if (text && !text.endsWith('\n')) append('\n');
            boundary();
        };
        const adjacent = (a, b, direction) => a && b &&
            Math.min(a.bottom, b.bottom) > Math.max(a.top, b.top) &&
            Math.abs(direction === 'rtl' ? a.left - b.right : a.right - b.left) <= 1;
        const visit = node => {
            if (text.length > limit) return;
            if (node.nodeType === Node.TEXT_NODE) {
                const raw = node.nodeValue || '', parent = node.parentElement;
                if (!allowed(parent, false, allowButton) || unpaintedText(parent)) { boundary(); return; }
                const value = raw.trim();
                if (!value) { if (raw) pendingSpace = true; return; }
                const range = document.createRange();
                range.setStart(node, raw.length - raw.trimStart().length);
                range.setEnd(node, raw.trimEnd().length);
                const rects = [...range.getClientRects()].filter(r => r.width > 0 && r.height > 0);
                if (!rendered(rects, parent)) { boundary(); return; }
                if (text && !/\s$/.test(text) && (pendingSpace || /^\s/.test(raw) ||
                        !adjacent(previous, rects[0], getComputedStyle(parent).direction))) append(' ');
                append(value.replace(/\s+/g, ' '));
                previous = rects[rects.length - 1];
                pendingSpace = /\s$/.test(raw);
                return;
            }
            if (node.nodeType !== Node.ELEMENT_NODE) return;
            if (!allowed(node, false, allowButton)) { boundary(); return; }
            if (node.matches('br')) { blockBoundary(); return; }
            const display = getComputedStyle(node).display;
            const block = !display.startsWith('inline') && display !== 'contents' &&
                node.namespaceURI === 'http://www.w3.org/1999/xhtml';
            if (block) blockBoundary();
            for (const child of node.childNodes) {
                visit(child);
                if (text.length > limit) break;
            }
            if (block) blockBoundary();
        };
        visit(root);
        return {text: text.slice(0, limit), truncated: text.length > limit};
    };
    const outermost = nodes => nodes.filter(el => !nodes.some(other => other !== el && other.contains(el)));
    const primary = outermost([...document.querySelectorAll('main, [role="main"]')].filter(el => visible(el)));
    const articles = outermost([...document.querySelectorAll('article')].filter(el => visible(el)));
    // Nested landmarks are one region. Multiple disjoint mains are ambiguous;
    // multiple articles without a main are a normal index/feed, observed as body.
    if (primary.length > 1) return null;
    const region = primary[0] || (articles.length === 1 ? articles[0] : document.body);
    if (!region || !visible(region)) return null;
    const content = textOf(region, 50000);
    const anchors = [...region.querySelectorAll('a[href], a[xlink\\:href]')].filter(el => visible(el));
    const controls = [...region.querySelectorAll('input, textarea, select, button')].filter(el => visible(el, true, true));
    const visualLabel = el => {
        const result = textOf(el, 513, el.matches('button'));
        if (result.truncated) return null;
        return result.text.trim().replace(/\s+/g, ' ');
    };
    const agree = names => {
        if (names.includes(null)) return null;
        const unique = [...new Set(names.filter(Boolean).map(x => x.trim().replace(/\s+/g, ' ')))];
        return unique.length > 1 ? null : (unique[0] || '');
    };
    const accessibleLabel = el => {
        const direct = (el.getAttribute('aria-label') || '').trim();
        const refs = (el.getAttribute('aria-labelledby') || '').trim().split(/\s+/).filter(Boolean);
        if (!refs.length) return direct;
        const names = [];
        for (const id of refs) {
            const matches = [...document.querySelectorAll('[id]')].filter(node => node.id === id);
            if (matches.length !== 1 || !region.contains(matches[0]) || !visible(matches[0])) return null;
            const label = visualLabel(matches[0]);
            if (!label) return null;
            names.push(label);
        }
        return agree([direct, names.join(' ')]);
    };
    const links = anchors.slice(0, 100).map(el => {
        const title = el.namespaceURI === 'http://www.w3.org/2000/svg' ?
            (el.querySelector(':scope > title')?.textContent || '').trim() : '';
        const label = agree([visualLabel(el), accessibleLabel(el), title]);
        try {
            const href = el.getAttribute('href') ?? el.getAttributeNS('http://www.w3.org/1999/xlink', 'href');
            if (href === null) return null;
            const url = new URL(href, document.baseURI);
            if (!label || label.length > 512 || url.href.length > 4096 ||
                !['http:', 'https:'].includes(url.protocol) || url.username || url.password) return null;
            return {label, url: url.href};
        } catch { return null; }
    });
    const fields = controls.slice(0, 100).map(el => {
        const names = Array.from(el.labels || []).filter(node => region.contains(node) && visible(node)).map(visualLabel);
        if (names.includes(null)) return null;
        const label = agree([names.filter(Boolean).join(' '), accessibleLabel(el),
                             el.tagName === 'BUTTON' ? visualLabel(el) : '']);
        if (!label || label.length > 512) return null;
        return {label, kind: el.tagName === 'INPUT' ? el.type : el.tagName.toLowerCase(),
                disabled: el.matches(':disabled'), read_only: el.readOnly === true};
    });
    return {url: location.href, title: document.title.slice(0, 512),
            text: content.text, truncated: content.truncated,
            links: links.filter(Boolean), fields: fields.filter(Boolean),
            links_truncated: anchors.length > 100 || links.includes(null),
            fields_truncated: controls.length > 100 || fields.includes(null)};
}"""


class ObservationUnavailable(ValueError):
    """No usable observation; do not convert to a successful read."""


def _http_url(value: str):
    # Syntax validation only, not permission, origin trust or SSRF protection.
    if not isinstance(value, str) or not value or len(value) > MAX_URL or any(
        char.isspace() or ord(char) < 32 or ord(char) == 127 or char == "\\"
        for char in value
    ):
        raise ObservationUnavailable("invalid web URL")
    try:
        parts = urlsplit(value)
        if (parts.scheme not in {"http", "https"} or not parts.hostname
                or parts.username is not None or parts.password is not None):
            raise ValueError
        _ = parts.port
        return parts
    except ValueError:
        raise ObservationUnavailable("invalid web URL") from None


@dataclass(frozen=True)
class ObservedLink:
    label: str
    url: str

    def __post_init__(self):
        _http_url(self.url)
        if not isinstance(self.label, str) or not self.label.strip() or len(self.label) > MAX_TITLE:
            raise ObservationUnavailable("invalid link label")


@dataclass(frozen=True)
class ObservedField:
    """Label and type only; no input value, secret, option or form submission."""
    label: str
    kind: str
    disabled: bool
    read_only: bool

    def __post_init__(self):
        if (not isinstance(self.label, str) or not self.label.strip()
                or len(self.label) > MAX_TITLE or not isinstance(self.kind, str)
                or not self.kind.strip() or len(self.kind) > 32
                or type(self.disabled) is not bool or type(self.read_only) is not bool):
            raise ObservationUnavailable("invalid field observation")


@dataclass(frozen=True)
class PageRead:
    url: str
    title: str
    text: str
    truncated: bool
    links: tuple[ObservedLink, ...] = ()
    fields: tuple[ObservedField, ...] = ()
    links_truncated: bool = False
    fields_truncated: bool = False

    def __post_init__(self):
        _http_url(self.url)
        if (not isinstance(self.title, str) or len(self.title) > MAX_TITLE
                or not isinstance(self.text, str)
                or len(self.text) > MAX_TEXT or type(self.truncated) is not bool):
            raise ObservationUnavailable("unreadable or invalid main content")
        if (not isinstance(self.links, tuple) or len(self.links) > MAX_LINKS
                or any(not isinstance(item, ObservedLink) for item in self.links)
                or not isinstance(self.fields, tuple) or len(self.fields) > MAX_FIELDS
                or any(not isinstance(item, ObservedField) for item in self.fields)
                or type(self.links_truncated) is not bool
                or type(self.fields_truncated) is not bool):
            raise ObservationUnavailable("invalid observed controls")
        # A form-only page is observable, but never becomes source evidence.
        if not self.text.strip() and not self.links and not self.fields:
            raise ObservationUnavailable("no usable page observation")

    def exact_link(self, label: str, url: str) -> ObservedLink:
        """Resolve only a selected observed pair; this is not permission to visit."""
        if self.links_truncated:
            raise ObservationUnavailable("incomplete link inventory")
        matches = [link for link in self.links if link.label == label and link.url == url]
        if len(matches) != 1:
            raise ObservationUnavailable("missing or ambiguous observed link")
        return matches[0]


async def read_page(page, *, timeout_s: float = 10.0) -> PageRead:
    """Observe a supplied async Playwright Page; no network action is requested.

    URL change is detected, but same-URL document replacement is not ruled out.
    This is not a lease or a postcondition for an effect. Page content is
    untrusted and must not be executed as instructions.
    """
    if (not _seconds(timeout_s) or timeout_s <= 0):
        raise ValueError("positive finite timeout required")
    before = page.url
    _http_url(before)
    try:
        raw = await asyncio.wait_for(page.evaluate(_READ), timeout_s)
    except Exception:
        raise ObservationUnavailable("page observation unavailable") from None
    if (not isinstance(raw, dict) or set(raw) != {
            "url", "title", "text", "truncated", "links", "fields", "links_truncated", "fields_truncated"}
            or raw["url"] != before or page.url != before):
        raise ObservationUnavailable("page changed or malformed observation")
    if (not isinstance(raw["links"], list) or len(raw["links"]) > MAX_LINKS
            or not isinstance(raw["fields"], list) or len(raw["fields"]) > MAX_FIELDS):
        raise ObservationUnavailable("invalid controls")
    try:
        links = tuple(ObservedLink(**item) for item in raw["links"])
        fields = tuple(ObservedField(**item) for item in raw["fields"])
        return PageRead(raw["url"], raw["title"], raw["text"], raw["truncated"],
                        links, fields, raw["links_truncated"], raw["fields_truncated"])
    except (TypeError, ValueError):
        raise ObservationUnavailable("invalid page or controls") from None


@dataclass(frozen=True)
class SourceExcerpt:
    page: PageRead
    quote: str

    def __post_init__(self):
        if (not isinstance(self.page, PageRead) or not isinstance(self.quote, str)
                or not self.quote.strip() or self.quote not in self.page.text):
            raise ObservationUnavailable("quote absent from observed text")


def observed_iso_date(excerpt: SourceExcerpt, literal: str) -> date:
    """Validate an explicit ISO date, not whether it is publication/event time.

    Its semantic role must be established from source context by the researcher;
    other date formats and relative dates stay unresolved in this preparation.
    """
    if (not isinstance(literal, str) or len(literal) != 10
            or literal not in excerpt.quote):
        raise ObservationUnavailable("date absent from observed excerpt")
    try:
        result = date.fromisoformat(literal)
    except ValueError:
        raise ObservationUnavailable("invalid date") from None
    if result.isoformat() != literal:
        raise ObservationUnavailable("noncanonical date")
    # Validate boundaries in the full observed region, not a clipped quote.
    start = excerpt.page.text.find(excerpt.quote)
    if excerpt.page.text.find(excerpt.quote, start + 1) != -1 or excerpt.quote.count(literal) != 1:
        raise ObservationUnavailable("ambiguous date evidence")
    start += excerpt.quote.index(literal)
    text = excerpt.page.text
    if ((start and text[start - 1].isalnum())
            or (start + 10 < len(text) and text[start + 10].isalnum())
            or (excerpt.page.truncated and start + 10 == len(text))):
        raise ObservationUnavailable("date is not a complete token")
    return result


@dataclass(frozen=True)
class DatedSource:
    """Separate, explicit optional date evidence; never copy one role to another."""
    excerpt: SourceExcerpt
    publication: tuple[SourceExcerpt, str] | None = None
    event: tuple[SourceExcerpt, str] | None = None

    def __post_init__(self):
        if not isinstance(self.excerpt, SourceExcerpt):
            raise ObservationUnavailable("missing source evidence")
        for item in (self.publication, self.event):
            if item is not None:
                if (not isinstance(item, tuple) or len(item) != 2
                        or not isinstance(item[0], SourceExcerpt)
                        or item[0].page != self.excerpt.page):
                    raise ObservationUnavailable("date from a different observation")
                observed_iso_date(*item)

    @property
    def publication_date(self):
        return None if self.publication is None else observed_iso_date(*self.publication)

    @property
    def event_date(self):
        return None if self.event is None else observed_iso_date(*self.event)


@dataclass(frozen=True)
class ReviewedClaim:
    """A proposed normalized value with observed evidence, not a true fact.

    editorial_group is optional reviewed provenance. Different domains alone
    never establish independent reporting. A group is an input to review,
    not something the URL or a model response proves.
    """
    value: str
    evidence: DatedSource
    editorial_group: str | None = None

    def __post_init__(self):
        if (not isinstance(self.value, str) or not self.value.strip()
                or not isinstance(self.evidence, DatedSource)
                or (self.editorial_group is not None and
                    (not isinstance(self.editorial_group, str) or
                     not self.editorial_group.strip()))):
            raise ValueError("invalid reviewed claim")


@dataclass(frozen=True)
class ClaimAssessment:
    values: tuple[str, ...]
    source_urls: tuple[str, ...]
    reviewed_group_candidates: tuple[tuple[str, str], ...]
    claims: tuple[ReviewedClaim, ...]

    @property
    def conflicting(self) -> bool:
        return len(self.values) > 1


def assess_claim(claims: tuple[ReviewedClaim, ...]) -> ClaimAssessment:
    """Preserve competing values and evidence. No majority vote or truth claim.

    Candidate groups are deduplicated within each normalized value by known
    group, exact host and identical observed region. Near-duplicate syndication
    and shared ownership still require independent review.
    """
    if not isinstance(claims, tuple) or not claims or any(
        not isinstance(claim, ReviewedClaim) for claim in claims
    ):
        raise ValueError("at least one reviewed claim required")
    values = tuple(dict.fromkeys(claim.value for claim in claims))
    urls = tuple(dict.fromkeys(claim.evidence.excerpt.page.url for claim in claims))
    candidates = []
    for value in sorted(values):
        matching = [claim for claim in claims if claim.value == value]
        # Connected duplicate components, not a greedy first-seen count.
        # Unknown-group records may connect duplicates but never add a group.
        parent = list(range(len(matching)))
        def root(index):
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index
        seen = {}
        groups = {}
        for index, claim in enumerate(matching):
            page = claim.evidence.excerpt.page
            host = _http_url(page.url).hostname.rstrip(".").casefold()
            keys = [("host", host), ("text", page.text)]
            if claim.editorial_group is not None:
                group = claim.editorial_group.strip().casefold()
                groups[index] = group
                keys.append(("group", group))
            for key in keys:
                if key in seen:
                    parent[root(index)] = root(seen[key])
                else:
                    seen[key] = index
        components = {}
        for index, group in groups.items():
            components.setdefault(root(index), set()).add(group)
        candidates.extend((value, group) for group in
                          sorted(min(members) for members in components.values()))
    return ClaimAssessment(values, urls, tuple(candidates), claims)


def _seconds(value) -> bool:
    # Bounds before isfinite avoid overflow from arbitrary-size Python integers.
    return (type(value) in (int, float) and 0 <= value <= 10**12
            and isfinite(value))


def video_id(url: str) -> str:
    parts = _http_url(url)
    if parts.scheme != "https" or parts.port not in (None, 443):
        raise ObservationUnavailable("unsupported video URL")
    host = parts.hostname
    if host in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
        if parts.path == "/watch":
            values = parse_qs(parts.query, keep_blank_values=True).get("v", [])
            candidate = values[0] if len(values) == 1 else ""
        else:
            path = parts.path.split("/")
            candidate = path[2] if len(path) == 3 and path[1] in {"embed", "shorts", "live"} else ""
    elif host == "youtu.be":
        candidate = parts.path[1:] if parts.path.startswith("/") else ""
    else:
        candidate = ""
    if not _VIDEO_ID.fullmatch(candidate):
        raise ObservationUnavailable("unsupported or ambiguous video identity")
    return candidate


@dataclass(frozen=True)
class VideoObservation:
    """Values from the *actual* owned player, not the proposed action or page URL."""
    url: str
    state: int
    position_s: float
    duration_s: float

    def __post_init__(self):
        video_id(self.url)
        if (type(self.state) is not int or self.state not in {-1, 0, 1, 2, 3, 5}
                or any(not _seconds(v) for v in (self.position_s, self.duration_s))
                or self.duration_s <= 0 or self.position_s > self.duration_s):
            raise ObservationUnavailable("unknown player state or duration")

    def matches_state(self, expected_id: str, expected_state: int) -> bool:
        # IFrame API: 1 = playing, 2 = paused. Buffering is neither.
        return (type(expected_state) is int and expected_state in (1, 2)
                and video_id(self.url) == expected_id and self.state == expected_state)

    def matches_position(self, expected_id: str, target_s: float) -> bool:
        # One second observation tolerance, not a claim of causal effect.
        return (_seconds(target_s) and target_s <= self.duration_s
                and video_id(self.url) == expected_id
                and abs(self.position_s - target_s) <= 1.0)


# Only the caller-owned IFrame API player JSHandle on a trusted player host.
_READ_PLAYER = """player => {
    const url = player.getVideoUrl();
    const state = player.getPlayerState();
    const position_s = player.getCurrentTime();
    const duration_s = player.getDuration();
    if (url !== player.getVideoUrl() || state !== player.getPlayerState()) return null;
    return {url, state, position_s, duration_s};
}"""


async def read_video(player, *, expected_id: str, timeout_s: float = 10.0) -> VideoObservation:
    """Read an existing IFrame player; no playback, seek, login or API setup.

    Only a later authorized Worker can establish causal action evidence.
    Live duration is elapsed broadcast time, not a fixed VOD seek boundary.
    """
    if not isinstance(expected_id, str) or not _VIDEO_ID.fullmatch(expected_id):
        raise ObservationUnavailable("invalid expected video identity")
    if not _seconds(timeout_s) or timeout_s <= 0:
        raise ValueError("positive finite timeout required")
    try:
        raw = await asyncio.wait_for(player.evaluate(_READ_PLAYER), timeout_s)
    except Exception:
        raise ObservationUnavailable("player observation unavailable") from None
    if not isinstance(raw, dict) or set(raw) != {"url", "state", "position_s", "duration_s"}:
        raise ObservationUnavailable("player changed or unavailable")
    result = VideoObservation(**raw)
    if video_id(result.url) != expected_id:
        raise ObservationUnavailable("different video")
    return result


@dataclass(frozen=True)
class Comparison:
    metric: str
    unit: str
    assumption: str
    baseline: Fraction
    alternative: Fraction
    difference: Fraction
    percent_change: Fraction | None


def compare_values(*, metric: str, unit: str, assumption: str,
                   baseline: Decimal, alternative: Decimal) -> Comparison:
    """Reproducible arithmetic; no model-supplied executable formula.

    Percentage is undefined with a zero baseline. Negative baseline uses
    the explicitly signed base, not an invented magnitude convention.
    """
    if any(not isinstance(v, str) or not v.strip() for v in (metric, unit, assumption)):
        raise ValueError("metric, common unit and assumption required")
    if any(not isinstance(v, Decimal) or not v.is_finite()
           or abs(v.as_tuple().exponent) > 1000 or len(v.as_tuple().digits) > 1000
           for v in (baseline, alternative)):
        raise ValueError("bounded finite Decimal inputs required")
    base, other = Fraction(baseline), Fraction(alternative)
    difference = other - base
    return Comparison(metric, unit, assumption, base, other, difference,
                      None if base == 0 else difference * 100 / base)
