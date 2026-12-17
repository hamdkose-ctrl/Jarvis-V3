"""Verify one public YouTube video identity; never give returned HTML authority."""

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
