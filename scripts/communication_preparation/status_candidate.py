"""Offline 16.3 evidence inspection. No transport, dispatch, or persisted state."""
import hashlib
import hmac
import json

from scripts.communication_preparation.provider_evidence import successful_object, utc_instant


def _identity(value):
    return type(value) is str and bool(value) and value == value.strip() and all(ord(c) >= 32 and ord(c) != 127 for c in value)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def whatsapp_status_observations(raw, signature, secret, *, business, phone, peer, message,
                                 not_before=None, observed_at=None):
    """Return matching signed status names; never a Core receipt or retry decision.

    Secret and expected IDs must come from the trusted account and durable
    attempt. Bounds are trusted UTC epoch seconds (attempt start and observation
    time), not values chosen by the webhook. Second-level precision cannot
    distinguish events within the same second. No server or webhook store here.
    """
    if (type(raw) is not bytes or type(secret) is not bytes or not secret
            or type(signature) is not str or not signature.isascii()
            or not all(_identity(x) for x in (business, phone, peer, message))
            or type(not_before) is not int or type(observed_at) is not int
            or not 0 < not_before <= observed_at <= 999999999999):
        return frozenset()
    expected = "sha256=" + hmac.new(secret, raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        return frozenset()
    try:
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        return frozenset()
    if not successful_object(payload) or payload.get("object") != "whatsapp_business_account":
        return frozenset()
    entries = payload.get("entry")
    if type(entries) is not list:
        return frozenset()
    states = set()
    for entry in entries:
        if not successful_object(entry) or entry.get("id") != business:
            continue
        changes = entry.get("changes")
        if type(changes) is not list:
            continue
        for change in changes:
            if not successful_object(change) or change.get("field") != "messages":
                continue
            value = change.get("value")
            if not successful_object(value) or value.get("messaging_product") != "whatsapp":
                continue
            metadata = value.get("metadata")
            if not successful_object(metadata) or metadata.get("phone_number_id") != phone:
                continue
            statuses = value.get("statuses")
            if type(statuses) is not list:
                continue
            for item in statuses:
                if (type(item) is not dict or item.get("id") != message
                        or item.get("recipient_id") != peer):
                    continue
                state, stamp = item.get("status"), item.get("timestamp")
                # A failed status may legitimately carry provider error details.
                if state != "failed" and not successful_object(item):
                    continue
                if (type(state) is str and state in ("sent", "delivered", "read", "failed")
                        and type(stamp) is str and 1 <= len(stamp) <= 12
                        and stamp.isascii() and stamp.isdecimal()
                        and not_before <= int(stamp) <= observed_at):
                    states.add(state)
    return frozenset(states)


def summarize_whatsapp_observations(states):
    """Combine observations order-independently; contradictory evidence is unknown."""
    if type(states) is not frozenset or not states <= {"sent", "delivered", "read", "failed"}:
        return "unknown"
    if "failed" in states:
        return "unknown" if states - {"failed"} else "failure_observed"
    for state in ("read", "delivered", "sent"):
        if state in states:
            return state + "_observed"
    return "unknown"


def outlook_sent_observation(payload, *, mailbox, observed_mailbox, immutable_id, sent_folder, not_before, not_after):
    """Inspect a read of the original immutable draft ID in the bound mailbox.

    Does not validate transport, body/recipients, or actual delivery. A missing
    item is unknown, never evidence that a second send is safe.
    """
    if (not all(_identity(x) for x in (mailbox, observed_mailbox, immutable_id, sent_folder))
            or mailbox != observed_mailbox or not successful_object(payload)
            or payload.get("id") != immutable_id or payload.get("parentFolderId") != sent_folder
            or payload.get("isDraft") is not False):
        return "unknown"
    try:
        lower, upper, sent = (utc_instant(value, graph_precision=True)
                              for value in (not_before, not_after, payload.get("sentDateTime")))
    except (ValueError, OverflowError):
        return "unknown"
    if lower <= sent <= upper:
        return "sent_copy_observed"
    return "unknown"
