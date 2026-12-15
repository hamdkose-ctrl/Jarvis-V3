"""Isolated 16.1/16.2 read-side API experiment; never imported by runtime.

The injected GET transport must be bound to an authenticated Gmail account and
fixed API origin. No credentials, writes, dispatch, retry, or permission here.
"""
import base64
import binascii
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from urllib.parse import quote

from scripts.communication_preparation.attachment_evidence import AttachmentObservation
from scripts.communication_preparation.mail_message import gmail_plain_message
from scripts.communication_preparation.provider_evidence import successful_object


class EvidenceError(ValueError):
    """Safe error code, without account, content, or provider response."""


def _id(value):
    if (type(value) is not str or not value or value != value.strip()
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise EvidenceError("invalid_identity")
    return value


def _segment(value):
    value = _id(value)
    if value in (".", ".."):
        raise EvidenceError("invalid_path_identity")
    return quote(value, safe="")


def _size(value):
    if type(value) is not int or value < 0:
        raise EvidenceError("invalid_size")
    return value


def _utc_millis(value):
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise EvidenceError("explicit_time_offset_required")
    if value.microsecond % 1000:
        raise EvidenceError("millisecond_precision_required")
    delta = value.astimezone(timezone.utc) - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000


def _message_millis(value):
    if type(value) is not str or not value.isascii() or not value.isdecimal():
        raise EvidenceError("invalid_internal_date")
    try:
        return int(value)
    except ValueError:
        raise EvidenceError("invalid_internal_date") from None


def _decode(body, expected_size, max_bytes):
    if not successful_object(body) or _size(body.get("size")) != expected_size:
        raise EvidenceError("attachment_size_changed")
    if expected_size > max_bytes:
        raise EvidenceError("attachment_budget_exceeded")
    data = body.get("data")
    if type(data) is not str or len(data) > 4 * ((expected_size + 2) // 3):
        raise EvidenceError("invalid_attachment_data")
    try:
        raw = base64.b64decode(data + "=" * (-len(data) % 4), altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        raise EvidenceError("invalid_attachment_data") from None
    canonical = base64.urlsafe_b64encode(raw).decode("ascii")
    if data not in (canonical, canonical.rstrip("=")) or len(raw) != expected_size:
        raise EvidenceError("invalid_attachment_data")
    return raw


@dataclass(frozen=True)
class MessageObservation:
    message_id: str = field(repr=False)
    thread_id: str = field(repr=False)
    internal_millis: int


class GmailReadCandidate:
    """Explicit mailbox and provider IDs, never display-name routing.

    get(path, params) is a synchronous, developer-owned read transport returning
    parsed successful JSON; it must not redirect, refresh into another account,
    or log credentials. This experiment does not implement that transport.
    """
    def __init__(self, get, mailbox):
        self._get = get
        self._mailbox = _id(mailbox)
        if mailbox == "me" or "@" not in mailbox:
            raise EvidenceError("explicit_mailbox_required")
        self._root = "/gmail/v1/users/" + _segment(mailbox)

    def _read(self, suffix, **params):
        result = self._get(self._root + suffix, params)
        if not successful_object(result):
            raise EvidenceError("invalid_provider_response")
        return result

    def _account(self):
        if self._read("/profile").get("emailAddress") != self._mailbox:
            raise EvidenceError("mailbox_mismatch")

    def _message(self, message_id, *, format):
        result = self._read("/messages/" + _segment(message_id), format=format)
        if result.get("id") != message_id:
            raise EvidenceError("message_identity_mismatch")
        return result

    def search_window(self, start, end, *, max_pages):
        """Return observed IDs only after complete pagination, not estimated count.

        Gmail date strings use Pacific midnight. Numeric seconds prefilter a
        widened interval; internalDate then enforces exact [start, end) millis.
        A changing mailbox is not a transactional snapshot.
        """
        left, right = _utc_millis(start), _utc_millis(end)
        if left >= right or type(max_pages) is not int or max_pages < 1:
            raise EvidenceError("invalid_search_window")
        self._account()
        query = f"after:{left // 1000 - 1} before:{(right + 999) // 1000 + 1}"
        params = {"q": query, "maxResults": 500}
        tokens, messages = set(), {}
        for _ in range(max_pages):
            page = self._read("/messages", **params)
            if "messages" not in page and (type(page.get("resultSizeEstimate")) is not int
                    or page["resultSizeEstimate"] != 0):
                raise EvidenceError("missing_message_page")
            items = page.get("messages", [])
            if type(items) is not list:
                raise EvidenceError("invalid_message_page")
            for item in items:
                if not successful_object(item):
                    raise EvidenceError("invalid_message_page")
                mid, tid = _id(item.get("id")), _id(item.get("threadId"))
                if mid in messages and messages[mid] != tid:
                    raise EvidenceError("thread_identity_mismatch")
                messages[mid] = tid
            if "nextPageToken" not in page:
                break
            token = _id(page["nextPageToken"])
            if token in tokens:
                raise EvidenceError("repeated_page_token")
            tokens.add(token)
            params["pageToken"] = token
        else:
            raise EvidenceError("pagination_incomplete")
        observations = []
        for mid, tid in messages.items():
            message = self._message(mid, format="metadata")
            if message.get("threadId") != tid:
                raise EvidenceError("thread_identity_mismatch")
            millis = _message_millis(message.get("internalDate"))
            if left <= millis < right:
                observations.append(MessageObservation(mid, tid, millis))
        self._account()
        return tuple(sorted(observations, key=lambda item: (item.internal_millis, item.message_id)))

    def plain_message(self, message_id, *, max_bytes):
        """Read one authorized message candidate; sender header remains untrusted data."""
        _segment(message_id)
        if type(max_bytes) is not int or max_bytes < 1:
            raise EvidenceError("invalid_message_budget")
        self._account()
        payload = self._message(message_id, format="raw")
        result = gmail_plain_message(payload, self._mailbox, message_id, max_bytes=max_bytes)
        self._account()
        return result

    def attachment(self, message_id, part_id, *, max_bytes):
        """Return bytes + exact source and digest, not a path.

        The budget limits decoded bytes, not the upstream HTTP/JSON body; the
        eventual transport must independently bound that response.
        """
        _id(message_id)
        # Gmail can use the empty part ID for the root MIME part.
        if part_id != "":
            _id(part_id)
        elif type(part_id) is not str:
            raise EvidenceError("invalid_identity")
        if type(max_bytes) is not int or max_bytes < 0:
            raise EvidenceError("invalid_attachment_budget")
        self._account()
        message = self._message(message_id, format="full")
        pending, matches = [message.get("payload")], []
        while pending:
            part = pending.pop()
            if not successful_object(part) or type(part.get("parts", [])) is not list:
                raise EvidenceError("invalid_mime_tree")
            if part.get("partId") == part_id:
                matches.append(part)
            pending.extend(part.get("parts", []))
        if len(matches) != 1:
            raise EvidenceError("attachment_part_not_unique")
        part = matches[0]
        filename, mime = _id(part.get("filename")), _id(part.get("mimeType"))
        body = part.get("body")
        if not successful_object(body):
            raise EvidenceError("invalid_attachment_body")
        size = _size(body.get("size"))
        if size > max_bytes:
            raise EvidenceError("attachment_budget_exceeded")
        external = None
        if "attachmentId" in body:
            external = _id(body["attachmentId"])
            body = self._read("/messages/" + _segment(message_id) + "/attachments/" + _segment(external))
            if "attachmentId" in body and body["attachmentId"] != external:
                raise EvidenceError("attachment_identity_mismatch")
        raw = _decode(body, size, max_bytes)
        self._account()
        return AttachmentObservation("gmail", self._mailbox, message_id, part_id, external,
                                     filename, mime, size, sha256(raw).hexdigest(), raw)
