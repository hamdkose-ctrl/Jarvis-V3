"""Offline Gmail draft version observation, not a send authorization."""
import base64
from hashlib import sha256
import re

from scripts.communication_preparation.provider_evidence import successful_object


def _identity(value):
    return type(value) is str and bool(value) and value == value.strip()


def draft_observation(payload, *, mailbox, observed_mailbox, draft_id, message_id,
                      expected_digest, max_bytes):
    """Compare a previously observed exact raw MIME draft version.

    The authenticated read and expected digest must come from trusted owners.
    A matching observation is not permission, and does not close a race between
    reading a mutable draft and sending it. No network or effect here.
    """
    if (not all(_identity(x) for x in (mailbox, observed_mailbox, draft_id, message_id))
            or mailbox != observed_mailbox or type(max_bytes) is not int or max_bytes < 0
            or type(expected_digest) is not str or re.fullmatch("[0-9a-f]{64}", expected_digest) is None
            or not successful_object(payload) or payload.get("id") != draft_id):
        return "unknown"
    message = payload.get("message")
    if not successful_object(message) or not _identity(message.get("id")):
        return "unknown"
    labels = message.get("labelIds")
    if (type(labels) is not list or not all(_identity(label) for label in labels)
            or "DRAFT" not in labels or "SENT" in labels):
        return "unknown"
    if message["id"] != message_id:
        return "changed_version_observed"
    raw = message.get("raw")
    if (type(raw) is not str or not raw or len(raw) > 4 * ((max_bytes + 2) // 3)
            or re.fullmatch("[A-Za-z0-9_-]+={0,2}", raw) is None):
        return "unknown"
    try:
        data = base64.b64decode(raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True)
    except ValueError:
        return "unknown"
    encoded = base64.urlsafe_b64encode(data).decode("ascii")
    if not data or len(data) > max_bytes or raw not in (encoded, encoded.rstrip("=")):
        return "unknown"
    return ("same_version_observed" if sha256(data).hexdigest() == expected_digest
            else "changed_content_observed")
