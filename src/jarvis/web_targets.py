"""Typed destinations for browser navigation, without dispatch or authority.

The caller selects the search service or observed link explicitly. URLs are
proposals, never proof of public network access, navigation, or video playback.
The existing Core must authorize the exact destination and data exit.
"""

from enum import StrEnum
from urllib.parse import parse_qsl, urlencode, urlsplit

from .browser_observation import (DocumentState, LinkCandidate, PublicLinks, navigate,
                                  observe_public_links)
from .request import require_text
from .web_evidence import require_web_url


class SearchService(StrEnum):
    GOOGLE = "google"
    YOUTUBE = "youtube"


def search_destination(service: SearchService, query: str) -> str:
    """Construct only a URL; never send the query or select a service."""
    if not isinstance(service, SearchService):
        raise ValueError("explicit search service required")
    require_text(query, "search query")
    if len(query) > 500 or any(ord(ch) < 32 or ord(ch) == 127 for ch in query):
        raise ValueError("invalid search query")
    if service is SearchService.GOOGLE:
        return "https://www.google.com/search?" + urlencode({"q": query})
    return "https://www.youtube.com/results?" + urlencode({"search_query": query})


def selected_destination(observed: PublicLinks, candidate: LinkCandidate) -> str:
    """Return the exact observed URL; never re-resolve a label or click a node.

    Identical link entries may refer to the same destination. Distinct URLs
    are never conflated. The caller must still verify the observation's live
    document and authorize navigation, including redirect/data-exit policy.
    """
    if not isinstance(observed, PublicLinks) or not isinstance(candidate, LinkCandidate):
        raise ValueError("observed link candidate required")
    if candidate not in observed.links:
        raise ValueError("candidate outside supplied observation")
    return candidate.url


def require_video_id(value: str) -> None:
    if (type(value) is not str or len(value) != 11 or not value.isascii()
            or any(not (ch.isalnum() or ch in "-_") for ch in value)):
        raise ValueError("invalid YouTube video id")


def youtube_video_id(url: str) -> str:
    """Parse supported HTTPS watch/short-link destinations, not a player identity.

    Other routes (including shorts, embeds and redirect URLs) remain unsupported.
    Playlist and playback-offset parameters are not used as video identity.
    """
    require_web_url(url)
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.port is not None:
        raise ValueError("unsupported YouTube destination")
    if parsed.hostname in ("youtube.com", "www.youtube.com", "m.youtube.com"):
        if parsed.path != "/watch":
            raise ValueError("unsupported YouTube destination")
        values = [value for key, value in parse_qsl(parsed.query, keep_blank_values=True,
                                                   max_num_fields=64) if key == "v"]
        if len(values) != 1:
            raise ValueError("ambiguous YouTube video id")
        video_id = values[0]
    elif parsed.hostname == "youtu.be":
        video_id = parsed.path.removeprefix("/")
        if any(key == "v" for key, _ in parse_qsl(parsed.query, keep_blank_values=True,
                                                    max_num_fields=64)):
            raise ValueError("ambiguous YouTube video id")
    else:
        raise ValueError("unsupported YouTube destination")
    require_video_id(video_id)
    return video_id


def youtube_watch_destination(video_id: str) -> str:
    """Canonical single-video URL; playlist and time offsets are not retained."""
    require_video_id(video_id)
    return "https://www.youtube.com/watch?" + urlencode({"v": video_id})


def selected_youtube_video(observed: PublicLinks, candidate: LinkCandidate) -> str:
    """Return the video ID of an explicitly selected observed link."""
    return youtube_video_id(selected_destination(observed, candidate))


def navigate_search(cdp, *, expected: DocumentState, service: SearchService,
                    query: str, admit, wait_s: float = 5.0) -> DocumentState | None:
    """Send an explicitly authorized search through the sole navigation path.

    Core must authorize the exact query, URL, network scope and tab lease.
    No automatic provider choice or retries.
    """
    return navigate(cdp, expected=expected, destination=search_destination(service, query),
                    admit=admit, wait_s=wait_s)


def navigate_selected_result(cdp, *, observed: PublicLinks, candidate: LinkCandidate,
                             admit, wait_s: float = 5.0) -> DocumentState | None:
    """Refresh the original scope; never substitute a changed search result.

    The destination is a literal URL, not a click on a possibly replaced node.
    A changed page or missing exact candidate is refused before admission.
    This is not proof of public network permission or platform media identity.
    """
    destination = selected_destination(observed, candidate)
    if not callable(admit):
        raise ValueError("navigation admission required")
    current = observe_public_links(cdp, expected=observed.document,
                                   region=observed.region, max_links=observed.max_links)
    if selected_destination(current, candidate) != destination:
        raise ValueError("selected result changed")
    return navigate(cdp, expected=current.document, destination=destination,
                    admit=admit, wait_s=wait_s)
