"""Offline Roadmap 16 evidence experiment.

Synthetic provider responses only. No credentials, network, sending, receipt
acceptance, runtime state or authorization. Results are observations to compare
with actual adapters after stages 11, 12, 14 and 15 are accepted.
"""
from scripts.communication_preparation.provider_evidence import successful_object, utc_instant


def _identity(value):
    return type(value) is str and bool(value.strip()) and value == value.strip()


def submission_observation(provider, http_status, payload, *, expected_peer=None):
    """Describe a documented synchronous response, never delivery or authorization.

    The caller must not treat this as verification of the HTTP origin, account,
    attempt, or actual recipient. Those require real authenticated observations.
    """
    if type(http_status) is not int:
        return "unknown"
    if provider == "outlook":
        # Graph sendMail returns 202 with no body. None denotes an empty body.
        return "accepted_without_identity" if http_status == 202 and payload is None else "unknown"
    if http_status != 200 or not successful_object(payload):
        return "unknown"
    if provider == "gmail":
        if "labelIds" in payload:
            labels = payload["labelIds"]
            if (type(labels) is not list or not all(_identity(label) for label in labels)
                    or "DRAFT" in labels or "SENT" not in labels):
                return "unknown"
        if _identity(payload.get("id")) and _identity(payload.get("threadId")):
            return "submission_with_identity"
    elif provider == "telegram_bot":
        result = payload.get("result")
        if payload.get("ok") is True and successful_object(result):
            message_id = result.get("message_id")
            chat = result.get("chat")
            # Message ID is chat-scoped; zero may be an unusable scheduled ID.
            if (type(message_id) is int and message_id > 0 and successful_object(chat)
                    and type(chat.get("id")) is int and type(expected_peer) is int
                    and expected_peer != 0 and chat["id"] == expected_peer):
                return "submission_with_peer_and_identity"
    elif provider == "whatsapp_business":
        contacts, messages = payload.get("contacts"), payload.get("messages")
        if (type(contacts) is list and len(contacts) == 1
                and type(messages) is list and len(messages) == 1
                and successful_object(contacts[0]) and successful_object(messages[0])
                and _identity(expected_peer) and contacts[0].get("wa_id") == expected_peer
                and _identity(messages[0].get("id"))):
            return "submission_with_peer_and_identity"
    return "unknown"


def _interval(start, end):
    left, right = utc_instant(start), utc_instant(end)
    if left >= right:
        raise ValueError("non-positive interval")
    return left, right


def google_freebusy_observation(payload, calendar_ids, start, end):
    """Inspect complete synthetic Google freeBusy evidence for a given interval.

    Unknown or partial evidence must never be called free. This is not a
    reservation: even complete current evidence cannot guarantee later availability.
    """
    left, right = _interval(start, end)
    if (type(calendar_ids) is not tuple or not calendar_ids
            or not all(_identity(x) for x in calendar_ids)
            or len(set(calendar_ids)) != len(calendar_ids)):
        raise ValueError("expected distinct calendar identities")
    if not successful_object(payload) or type(payload.get("calendars")) is not dict:
        return "unknown"
    calendars = payload["calendars"]
    try:
        # The response must cover the requested window, not merely some other day.
        observed_left, observed_right = _interval(payload.get("timeMin"), payload.get("timeMax"))
    except (ValueError, OverflowError):
        return "unknown"
    if observed_left > left or observed_right < right:
        return "unknown"
    conflict = False
    for identity in calendar_ids:
        item = calendars.get(identity)
        if not successful_object(item) or type(item.get("busy")) is not list:
            return "unknown"
        for interval in item["busy"]:
            if not successful_object(interval):
                return "unknown"
            try:
                busy_left, busy_right = _interval(interval.get("start"), interval.get("end"))
            except (ValueError, OverflowError):
                return "unknown"
            if left < busy_right and busy_left < right:
                conflict = True
    return "conflict_observed" if conflict else "no_conflict_observed"
