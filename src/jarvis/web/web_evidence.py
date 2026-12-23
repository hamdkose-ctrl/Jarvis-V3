"""Bind literal source excerpts to one observed document, not to a URL alone.

Data only: the browser adapter supplies the actual public-content observation.
Neither a fingerprint nor an excerpt proves access, truth, independence of
sources, or the meaning of a date. Core owns accepted results and persistence.
No network, model, store, or authorization is provided here.
"""

from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
import json
import re
from urllib.parse import urlsplit

from jarvis.datapolicy import contains_secret
from jarvis.request import require_text, require_utc


def is_archive_abstract_url(url):
    return type(url) is str and re.fullmatch(
        r"https://arxiv\.org/abs/[0-9]{4}\.[0-9]{4,5}(?:v[1-9][0-9]*)?", url) is not None


def require_web_url(value: str) -> None:
    require_text(value, "source URL")
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 or char == "\\"
           for char in value):
        raise ValueError("invalid source URL")
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username is not None or parsed.password is not None):
            raise ValueError
        # Access validates malformed/out-of-range ports.
        if parsed.port == 0:
            raise ValueError
    except ValueError:
        raise ValueError("invalid source URL") from None


@dataclass(frozen=True, slots=True)
class PageObservation:
    """Immutable captured text. Caller must already exclude private content."""

    url: str = field(repr=False)
    document_id: str = field(repr=False)
    observed_at: datetime
    text: str = field(repr=False)
    links: tuple[str, ...] = field(default=(), repr=False)
    dateline: str | None = field(default=None, repr=False)
    fingerprint: str = field(init=False, repr=False)

    def __post_init__(self):
        require_web_url(self.url)
        require_text(self.document_id, "document identity")
        require_utc(self.observed_at)
        require_text(self.text, "observed text")
        # Exact text, URL, document, and observation time all participate.
        # Do not normalize away differences or use URL as content identity.
        if type(self.links) is not tuple or len(self.links) > 100:
            raise ValueError("invalid observed links")
        for link in self.links:
            require_web_url(link)
            if len(link) > 4096:
                raise ValueError("observed link exceeds bounds")
        if self.dateline is not None and (
                type(self.dateline) is not str or not 0 < len(self.dateline) <= 256 or not self.dateline.isprintable()):
            raise ValueError("invalid archive dateline")
        payload = json.dumps((self.url, self.document_id, self.observed_at.isoformat(),
                              self.text, self.links, self.dateline), ensure_ascii=True, separators=(",", ":"))
        object.__setattr__(self, "fingerprint", sha256(payload.encode("ascii")).hexdigest())


@dataclass(frozen=True, slots=True)
class SourceSpan:
    """Python string offsets into the exact captured text (end exclusive)."""

    fingerprint: str = field(repr=False)
    start: int
    end: int

    def __post_init__(self):
        if (type(self.fingerprint) is not str or len(self.fingerprint) != 64
                or any(char not in "0123456789abcdef" for char in self.fingerprint)):
            raise ValueError("invalid observation fingerprint")
        if type(self.start) is not int or type(self.end) is not int or not 0 <= self.start < self.end:
            raise ValueError("invalid source span")

    def extract(self, observation: PageObservation) -> str:
        if not isinstance(observation, PageObservation) or self.fingerprint != observation.fingerprint:
            raise ValueError("source observation mismatch")
        if self.end > len(observation.text):
            raise ValueError("source span outside observation")
        quote = observation.text[self.start:self.end]
        require_text(quote, "source excerpt")
        return quote


def bind_excerpt(observation: PageObservation, start: int, end: int, quote: str) -> SourceSpan:
    """Reject fabricated or misplaced quotes; never search and retarget them."""
    if not isinstance(observation, PageObservation):
        raise ValueError("page observation required")
    require_text(quote, "proposed excerpt")
    span = SourceSpan(observation.fingerprint, start, end)
    if span.extract(observation) != quote:
        raise ValueError("excerpt does not match captured text")
    return span


def valid_public_query(query):
    """Shared validation for explicit public browser and video search text."""
    return (type(query) is str and 0 < len(query) <= 100 and query.strip() == query
            and "  " not in query and any(ch.isalnum() for ch in query)
            and all(ch.isalnum() or ch in " -" for ch in query)
            and not contains_secret(query))
