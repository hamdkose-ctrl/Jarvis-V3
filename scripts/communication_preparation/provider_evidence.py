"""Offline provider response validation; not authentication or authority."""
from datetime import datetime, timezone
import re


_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt](?:[01][0-9]|2[0-3]):"
    r"[0-5][0-9]:[0-5][0-9](?:\.(?P<fraction>[0-9]{1,7}))?"
    r"(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def successful_object(payload):
    """Reject contradictory top-level failure envelopes, even with valid IDs."""
    return (type(payload) is dict and "error" not in payload
            and "error_code" not in payload
            and ("errors" not in payload or payload["errors"] == [])
            and ("ok" not in payload or payload["ok"] is True))


def utc_instant(value, *, graph_precision=False):
    """Parse RFC3339 instants without silently losing time precision.

    Graph may emit seven fraction digits; accept the seventh only if zero.
    Leap seconds are outside datetime's supported range.
    """
    match = _TIMESTAMP.fullmatch(value) if type(value) is str else None
    if match is None:
        raise ValueError("unsupported_rfc3339_timestamp")
    fraction = match.group("fraction") or ""
    if len(fraction) > 6 and (not graph_precision or fraction[6:] != "0"):
        raise ValueError("unsupported_timestamp_precision")
    return datetime.fromisoformat(value.upper()).astimezone(timezone.utc)
