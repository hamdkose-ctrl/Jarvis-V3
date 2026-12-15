"""16.4 offline time and event evidence; no transport, writes or scheduler."""
from datetime import date, datetime, timedelta, timezone, tzinfo

from scripts.communication_preparation.provider_evidence import successful_object


def local_instant(wall, zone, *, offset=None):
    """Convert an explicit local wall time; never silently choose a DST fold."""
    if not isinstance(wall, datetime) or wall.tzinfo is not None or not isinstance(zone, tzinfo):
        raise ValueError("local_time_and_zone_required")
    if offset is not None and not isinstance(offset, timedelta):
        raise ValueError("invalid_offset")
    candidates = set()
    for fold in (0, 1):
        aware = wall.replace(tzinfo=zone, fold=fold)
        instant = aware.astimezone(timezone.utc)
        back = instant.astimezone(zone)
        if back.replace(tzinfo=None) == wall and (offset is None or back.utcoffset() == offset):
            candidates.add(instant)
    if len(candidates) != 1:
        raise ValueError("ambiguous_local_time" if candidates else "nonexistent_or_mismatched_local_time")
    return candidates.pop()


def all_day_window(start, end, zone):
    """Calendar end date is exclusive; a local day need not be 24 hours."""
    if type(start) is not date or type(end) is not date or start >= end:
        raise ValueError("invalid_date_range")
    return (local_instant(datetime.combine(start, datetime.min.time()), zone),
            local_instant(datetime.combine(end, datetime.min.time()), zone))


def _id(value):
    return type(value) is str and bool(value.strip()) and value == value.strip() and not any(ord(c) < 32 or ord(c) == 127 for c in value)


def event_version_observation(payload, *, account, observed_account, calendar, observed_calendar,
                              event_id, etag):
    """Inspect the same event version. No permission, mutation or delivery claim.

    Account/calendar observations must be bound to the authenticated GET by its
    owner. The later write still needs If-Match and a live Core authorization.
    """
    if (not all(_id(x) for x in (account, observed_account, calendar, observed_calendar, event_id, etag))
            or account != observed_account or calendar != observed_calendar
            or not successful_object(payload) or payload.get("id") != event_id
            or not _id(payload.get("etag"))):
        return "unknown"
    if payload.get("status") not in ("confirmed", "tentative", "cancelled"):
        return "unknown"
    if payload["status"] == "cancelled":
        return "cancelled_observed"
    return "same_version_observed" if payload["etag"] == etag else "changed_version_observed"
