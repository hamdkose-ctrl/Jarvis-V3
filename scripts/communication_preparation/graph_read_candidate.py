"""Offline Graph read candidate. Inject a trusted, account-bound GET transport."""
import base64
from datetime import datetime, timezone
from hashlib import sha256
from urllib.parse import quote, urlencode, urlsplit

from scripts.communication_preparation.attachment_evidence import AttachmentObservation
from scripts.communication_preparation.mail_message import graph_plain_message


ORIGIN = "https://graph.microsoft.com"
ROOT = ORIGIN + "/v1.0/me"
PREFER = 'IdType="ImmutableId"'


def _id(value):
    if (type(value) is not str or not value or value != value.strip()
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or value in (".", "..")):
        raise ValueError("invalid_identity")
    return value


def _instant(value):
    if type(value) is not str or "T" not in value:
        raise ValueError("invalid_time")
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise ValueError("invalid_time")
    return dt.astimezone(timezone.utc)


def _next(url):
    # Follow the provider's opaque query only on the same collection and origin.
    if type(url) is not str or any(ord(c) <= 32 or ord(c) == 127 for c in url):
        raise ValueError("invalid_next_link")
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc != "graph.microsoft.com"
            or parts.path != "/v1.0/me/messages" or parts.fragment or not parts.query):
        raise ValueError("invalid_next_link")
    return url


class GraphReadCandidate:
    """Delegated own-mailbox route only; no shared/other account fallback.

    get(url, headers) must reject redirects, bind tenant/token and bound response
    size before JSON decode. This candidate does not implement OAuth/transport.
    """
    def __init__(self, get, account_id):
        self._get = get
        self._account_id = _id(account_id)

    def _read(self, url, *, plain=False):
        prefer = PREFER + ', outlook.body-content-type="text"' if plain else PREFER
        value = self._get(url, {"Prefer": prefer})
        if type(value) is not dict or "error" in value:
            raise ValueError("invalid_response")
        return value

    def _account(self):
        if self._read(ROOT + "?$select=id").get("id") != self._account_id:
            raise ValueError("account_mismatch")

    def search_window(self, start, end, *, max_pages):
        left, right = _instant(start), _instant(end)
        if left >= right or type(max_pages) is not int or max_pages < 1:
            raise ValueError("invalid_window")
        self._account()
        query = {"$select": "id,receivedDateTime", "$filter":
                 f"receivedDateTime ge {left.isoformat()} and receivedDateTime lt {right.isoformat()}"}
        url = ROOT + "/messages?" + urlencode(query)
        seen, items = set(), {}
        for _ in range(max_pages):
            if url in seen:
                raise ValueError("repeated_next_link")
            seen.add(url)
            page = self._read(url)
            if type(page.get("value")) is not list:
                raise ValueError("invalid_page")
            for item in page["value"]:
                if type(item) is not dict:
                    raise ValueError("invalid_page")
                mid, received = _id(item.get("id")), _instant(item.get("receivedDateTime"))
                if mid in items and items[mid] != received:
                    raise ValueError("message_changed")
                items[mid] = received
            if "@odata.nextLink" not in page:
                break
            url = _next(page["@odata.nextLink"])
        else:
            raise ValueError("pagination_incomplete")
        self._account()
        return tuple(sorted((mid, stamp) for mid, stamp in items.items() if left <= stamp < right))

    def plain_message(self, message_id, *, max_bytes):
        """Read a text body without rendering HTML or treating From as authority."""
        mid = _id(message_id)
        if type(max_bytes) is not int or max_bytes < 1:
            raise ValueError("invalid_message_budget")
        self._account()
        url = ROOT + "/messages/" + quote(mid, safe="") + "?$select=id,from,subject,body"
        payload = self._read(url, plain=True)
        result = graph_plain_message(payload, self._account_id, mid, max_bytes=max_bytes)
        self._account()
        return result

    def attachment(self, message_id, attachment_id, *, max_bytes):
        mid, aid = _id(message_id), _id(attachment_id)
        if type(max_bytes) is not int or max_bytes < 0:
            raise ValueError("invalid_budget")
        self._account()
        path = ROOT + "/messages/" + quote(mid, safe="")
        if self._read(path + "?$select=id").get("id") != mid:
            raise ValueError("message_mismatch")
        item = self._read(path + "/attachments/" + quote(aid, safe=""))
        if item.get("id") != aid or item.get("@odata.type") != "#microsoft.graph.fileAttachment":
            raise ValueError("unsupported_or_wrong_attachment")
        size, data = item.get("size"), item.get("contentBytes")
        if (type(size) is not int or not 0 <= size <= max_bytes or type(data) is not str
                or len(data) != 4 * ((size + 2) // 3)):
            raise ValueError("invalid_attachment_size")
        try:
            raw = base64.b64decode(data, validate=True)
        except ValueError:
            raise ValueError("invalid_attachment_data") from None
        if len(raw) != size or base64.b64encode(raw).decode("ascii") != data:
            raise ValueError("invalid_attachment_data")
        name, mime = _id(item.get("name")), _id(item.get("contentType"))
        self._account()
        # No path selection, logging or file write; this is a source observation.
        return AttachmentObservation("outlook", self._account_id, mid, None, aid,
                                     name, mime, size, sha256(raw).hexdigest(), raw)
