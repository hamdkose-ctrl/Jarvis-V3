"""Verify one public YouTube video identity; never give returned HTML authority."""

from contextlib import ExitStack, suppress
from html.parser import HTMLParser
from math import isfinite
from time import monotonic
import json
import re
from urllib.parse import urlencode

from jarvis.datapolicy import contains_secret
from jarvis.web.web_evidence import valid_public_query


YOUTUBE_HOST = "www.youtube.com"
YOUTUBE_SITE = f"https://{YOUTUBE_HOST}/"
MEDIA_OPERATIONS = frozenset(("play", "pause", "forward"))
_NO_AD = ":not(.ad-showing):not(.ad-interrupting)"
_PLAYER_SAMPLE = """target => {
    const roots = document.querySelectorAll('ytd-watch-flexy[video-id]:not([hidden])');
    if (location.href !== target || document.visibilityState !== 'visible' || roots.length !== 1 ||
        document.querySelector('link[rel=canonical]')?.href !== target ||
        roots[0].getAttribute('video-id') !== new URL(target).searchParams.get('v')) return null;
    const player = roots[0].querySelector('#movie_player');
    const videos = player?.querySelectorAll('video');
    if (!player || videos.length !== 1 || player.matches('.ad-showing,.ad-interrupting') ||
        [...player.querySelectorAll('.ytp-ad-player-overlay,.ytp-ad-text-overlay')].some(
            x => x.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}))) return null;
    const rect = player.getBoundingClientRect();
    const visible = Math.max(0, Math.min(innerWidth,rect.right)-Math.max(0,rect.left)) *
                    Math.max(0, Math.min(innerHeight,rect.bottom)-Math.max(0,rect.top));
    if (rect.width < 200 || rect.height < 200 || visible <= rect.width * rect.height / 2) return null;
    const media=videos[0];
    return {epoch:performance.timeOrigin, paused:media.paused, ready:media.readyState,
            duration:media.duration, position:media.currentTime, changing:media.seeking, ended:media.ended,
            rate:media.playbackRate, time:performance.now()/1000};
}"""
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


def search_url(query):
    if not valid_public_query(query):
        raise ValueError("unsupported public YouTube search query")
    return YOUTUBE_SITE + "results?" + urlencode({"search_query": query})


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
        self._target = None

    def close(self):
        resources, self._resources = self._resources, None
        self._page = self._browser = self._target = None
        if resources is not None:
            # A browser closed by the user is already gone. ExitStack still runs all cleanup.
            with suppress(Exception):
                resources.close()

    def show(self, url, admit):
        return self._show(canonical_video_url(url), admit)

    def search(self, query, admit):
        return self._show(search_url(query), admit, is_search=True)

    def _show(self, target, admit, *, is_search=False):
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
                if is_search:
                    page.locator("ytd-search ytd-video-renderer a#video-title").first.wait_for(
                        state="visible", timeout=7_000)
                    if page.url != target:
                        return None
                self._page, self._browser, self._target = page, browser, target
                self._resources = resources.pop_all()
        except Exception:
            # A guarded local effect could have opened; never resend or claim success.
            return None
        return True


    @staticmethod
    def _sample(page, target, *, allow_seek_buffer=False):
        sample = page.evaluate(_PLAYER_SAMPLE, target)
        if type(sample) is not dict or any(
            type(sample.get(key)) not in (int, float) or not isfinite(sample[key])
            for key in ("epoch", "position", "duration")
        ):
            return None
        if (type(sample.get("paused")) is not bool or type(sample.get("changing")) is not bool
                or sample.get("ended") is not False or type(sample.get("ready")) is not int
                or sample["ready"] < (1 if allow_seek_buffer else 2)
                or not 0 <= sample["position"] < sample["duration"]):
            return None
        return sample

    def control(self, url, operation, admit):
        """Send one native player gesture on the exact, visible, owned watch page."""
        target = canonical_video_url(url)
        if operation not in MEDIA_OPERATIONS or self._target != target or self._page is None:
            return False
        page = self._page
        admitted = False
        try:
            if not self._browser.is_connected() or page.is_closed() or page.url != target:
                return False
            before = self._sample(page, target)
            if (before is None or before["changing"] or (operation == "play" and not before["paused"])
                    or (operation == "pause" and before["paused"])
                    or (operation == "forward" and before["duration"] - before["position"] < 7)):
                return False
            root = f'ytd-watch-flexy[video-id="{video_id(url)}"] #movie_player{_NO_AD}'
            if operation == "forward":
                control = page.locator(root + " .ytp-progress-bar[role=slider]")
            else:
                label = "Play" if operation == "play" else "Pause"
                translated = "Oynat" if operation == "play" else "Duraklat"
                control = page.locator(root + f' button.ytp-play-button:is([aria-label^="{label}"],[aria-label^="{translated}"])')
            if control.count() != 1 or not control.is_visible():
                return False
            binding = json.dumps((target, before["epoch"], operation), separators=(",", ":"))
            if admit(binding) is not True:
                return False
            admitted = True
            current = self._sample(page, target)
            if (current is None or current["changing"] or current["epoch"] != before["epoch"]
                    or current["paused"] != before["paused"]):
                return None
            before = current
            if operation == "forward":
                control.press("ArrowRight", timeout=1_500)
            else:
                control.click(timeout=1_500)
            deadline = monotonic() + 2.5
            while monotonic() < deadline:
                # A seek can briefly leave an identified video with metadata only.
                # Keep observing in the existing window; never resend the gesture.
                after = self._sample(page, target, allow_seek_buffer=operation == "forward")
                if after is None or after["epoch"] != before["epoch"] or page.url != target:
                    return None
                if operation == "forward" and (after["paused"] != before["paused"]
                                               or after.get("rate") != before.get("rate")):
                    return None
                if after["ready"] >= 2 and not after["changing"]:
                    difference = after["position"] - before["position"]
                    if operation == "play" and not after["paused"] and difference >= 0.10:
                        return True
                    if operation == "pause" and after["paused"]:
                        return True
                    if operation == "forward":
                        try:
                            rate = before["rate"]
                            elapsed = after["time"] - before["time"]
                        except (KeyError, TypeError):
                            return None
                        if (type(rate) not in (int, float) or not isfinite(rate) or rate <= 0
                                or not isfinite(elapsed) or elapsed < 0):
                            return None
                        # Playback can stall, so bound its contribution rather than
                        # assuming every elapsed second actually advanced the video.
                        natural = 0 if before["paused"] else elapsed * rate
                        if difference - natural >= 4 and difference <= 7.5 + natural:
                            return True
                page.wait_for_timeout(80)
            return None
        except Exception:
            return None if admitted else False
