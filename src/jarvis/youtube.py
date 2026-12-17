"""Verify one public YouTube video identity; never give returned HTML authority."""

from contextlib import ExitStack, suppress
from html.parser import HTMLParser
import json
import re
from urllib.parse import urlencode

from .datapolicy import contains_secret


YOUTUBE_HOST = "www.youtube.com"
_VIDEO_URL = re.compile(
    r"https://(?:www\.youtube\.com/watch\?v=|youtu\.be/)([A-Za-z0-9_-]{11})"
)


def video_id(url):
    if type(url) is not str:
        raise ValueError("exact public YouTube video URL required")
    match = _VIDEO_URL.fullmatch(url)
    if match is None:
        raise ValueError("exact public YouTube video URL required")
    return match[1]


def canonical_video_url(url):
    return f"https://{YOUTUBE_HOST}/watch?v={video_id(url)}"


def valid_title(value):
    return (type(value) is str and 0 < len(value) <= 200 and value.isprintable()
            and value.strip() == value and not contains_secret(value))


class _EmbedIdentity(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.sources = []

    def handle_starttag(self, tag, attrs):
        if tag == "iframe":
            sources = [value for name, value in attrs if name == "src"]
            self.sources.append(sources[0] if len(sources) == 1 else None)


def read_video_identity(url, fetch):
    identity = video_id(url)
    path = "/oembed?" + urlencode({"url": canonical_video_url(url), "format": "json"})
    raw = fetch(YOUTUBE_HOST, path, media="application/json")
    try:
        data = json.loads(raw)
    except RecursionError as error:
        raise ValueError("invalid video metadata") from error
    if (type(data) is not dict or data.get("type") != "video"
            or data.get("provider_name") != "YouTube"
            or data.get("provider_url") not in ("https://www.youtube.com", "https://www.youtube.com/")
            or not valid_title(data.get("title"))):
        raise ValueError("unverified video metadata")
    markup = data.get("html")
    if type(markup) is not str or not 0 < len(markup) <= 4096:
        raise ValueError("unverified embed identity")
    parser = _EmbedIdentity()
    parser.feed(markup)
    parser.close()
    expected = f"https://{YOUTUBE_HOST}/embed/{identity}"
    if len(parser.sources) != 1 or parser.sources[0] not in (expected, expected + "?feature=oembed"):
        raise ValueError("embed does not match the requested video")
    return data["title"]


class OwnedYouTubeWindow:
    """A single visible first-party page; used only on the owning worker thread.

    No autoplay instruction, video DOM injection, personal profile or sign-in.
    Verifies the watch page, not the player state or a successful playback.
    """

    def __init__(self, playwright_factory):
        self._playwright = playwright_factory
        self._resources = None
        self._page = None
        self._browser = None

    def close(self):
        resources, self._resources = self._resources, None
        self._page = self._browser = None
        if resources is not None:
            # A browser closed by the user is already gone. ExitStack still runs all cleanup.
            with suppress(Exception):
                resources.close()

    def show(self, url, admit):
        target = canonical_video_url(url)
        if self._resources is not None:
            if self._browser.is_connected() and not self._page.is_closed():
                return False
            self.close()
        if admit(target) is not True:
            return False

        try:
            with ExitStack() as resources:
                playwright = resources.enter_context(self._playwright())
                browser = playwright.chromium.launch(
                    channel="chrome", headless=False, chromium_sandbox=True, timeout=15_000,
                    args=["--disable-background-networking"],
                )
                resources.callback(browser.close)
                context = browser.new_context(accept_downloads=False, service_workers="block")
                resources.callback(context.close)
                page = context.new_page()

                def preserve_watch_scope(route):
                    request = route.request
                    try:
                        frame = request.frame if request.is_navigation_request() else None
                        if frame is not None and frame.parent_frame is None:
                            if frame != page.main_frame or request.url != target or request.method != "GET":
                                route.abort()
                                return
                    except Exception:
                        route.abort()
                        return
                    # Never alter content, advertisements or the native player.
                    route.continue_()

                context.route("**/*", preserve_watch_scope)
                response = page.goto(target, wait_until="domcontentloaded", timeout=12_000)
                if (response is None or not response.ok or response.url != target
                        or page.is_closed() or page.url != target):
                    return None
                self._page, self._browser = page, browser
                self._resources = resources.pop_all()
        except Exception:
            # A guarded local effect could have opened; never resend or claim success.
            return None
        return True
