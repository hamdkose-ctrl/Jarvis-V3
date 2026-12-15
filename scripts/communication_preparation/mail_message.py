"""Offline plain-text message evidence; mail headers are claims, not authority."""
import base64
import json
from dataclasses import dataclass, field
from email import policy
from email.parser import BytesParser
from hashlib import sha256

from scripts.communication_preparation.provider_evidence import successful_object


@dataclass(frozen=True)
class MailMessage:
    provider: str
    mailbox: str = field(repr=False)
    message_id: str = field(repr=False)
    claimed_from: str = field(repr=False)
    subject: str = field(repr=False)
    text: str = field(repr=False)
    digest: str


def _budget(value):
    if type(value) is not int or value < 1:
        raise ValueError("invalid_message_budget")


def _address(value):
    if (type(value) is not str or not value or value != value.strip()
            or value.count("@") != 1 or any(c.isspace() or ord(c) < 32 for c in value)):
        raise ValueError("invalid_claimed_address")
    local, domain = value.rsplit("@", 1)
    if not local or not domain:
        raise ValueError("invalid_claimed_address")
    return local + "@" + domain.lower()


def matches_claimed_from(message, address):
    """Literal filter only; never resolve a recipient or authenticate a sender."""
    if not isinstance(message, MailMessage):
        raise ValueError("observed_message_required")
    return message.claimed_from == _address(address)


def gmail_plain_message(payload, mailbox, message_id, *, max_bytes):
    _budget(max_bytes)
    if not successful_object(payload) or payload.get("id") != message_id:
        raise ValueError("message_identity_mismatch")
    encoded = payload.get("raw")
    if type(encoded) is not str or len(encoded) > 4 * ((max_bytes + 2) // 3):
        raise ValueError("invalid_message_size")
    try:
        raw = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
    except ValueError:
        raise ValueError("invalid_message_data") from None
    canonical = base64.urlsafe_b64encode(raw).decode("ascii")
    if not raw or len(raw) > max_bytes or encoded not in (canonical, canonical.rstrip("=")):
        raise ValueError("invalid_message_data")
    try:
        message = BytesParser(policy=policy.default).parsebytes(raw)
        origins = message.get_all("From", [])
        subjects = message.get_all("Subject", [])
        if (message.defects or len(origins) != 1 or len(subjects) > 1
                or origins[0].defects or len(origins[0].addresses) != 1
                or (subjects and subjects[0].defects)):
            raise ValueError("invalid_message_headers")
        sender = _address(origins[0].addresses[0].addr_spec)
        # Only an ordinary plain body; no HTML, attached messages or files.
        body = message.get_body(preferencelist=("plain",))
        if body is None or body.get_filename() is not None or body.defects:
            raise ValueError("plain_body_unavailable")
        text = body.get_content(errors="strict")
        if body.defects or type(text) is not str or len(text.encode("utf-8")) > max_bytes:
            raise ValueError("invalid_message_body")
    except (UnicodeError, LookupError, AttributeError, RecursionError):
        raise ValueError("invalid_message_body") from None
    return MailMessage("gmail", mailbox, message_id, sender,
                       str(subjects[0]) if subjects else "", text, sha256(raw).hexdigest())


def graph_plain_message(payload, mailbox, message_id, *, max_bytes):
    _budget(max_bytes)
    if not successful_object(payload) or payload.get("id") != message_id:
        raise ValueError("message_identity_mismatch")
    origin, body, subject = payload.get("from"), payload.get("body"), payload.get("subject")
    if (not successful_object(origin) or not successful_object(origin.get("emailAddress"))
            or not successful_object(body) or body.get("contentType") != "text"
            or type(body.get("content")) is not str or type(subject) is not str):
        raise ValueError("plain_body_unavailable")
    sender = _address(origin["emailAddress"].get("address"))
    text = body["content"]
    if len(text.encode("utf-8")) + len(subject.encode("utf-8")) + len(sender.encode("utf-8")) > max_bytes:
        raise ValueError("invalid_message_size")
    # Hash the observed projection, not raw MIME or unobserved headers/attachments.
    # A JSON array preserves field boundaries and prevents concatenation ambiguity.
    raw = json.dumps(["outlook_plain_v1", sender, subject, text], ensure_ascii=False,
                     separators=(",", ":")).encode("utf-8")
    return MailMessage("outlook", mailbox, message_id, sender, subject, text, sha256(raw).hexdigest())
