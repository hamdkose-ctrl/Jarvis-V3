"""Synthetic time-zone and calendar version tests, no live account."""
from datetime import date, datetime, timedelta, timezone
import importlib.util
from io import BytesIO
from pathlib import Path
import struct
import unittest
from zoneinfo import ZoneInfo

_SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "communication_preparation" / "calendar_candidate.py"
_SPEC = importlib.util.spec_from_file_location("communication_calendar_candidate", _SOURCE)
probe = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(probe)


def fixture_zone():
    # Synthetic TZif, independent of Windows IANA data availability.
    transitions = [int(datetime(2026, 3, 29, 1, tzinfo=timezone.utc).timestamp()),
                   int(datetime(2026, 10, 25, 1, tzinfo=timezone.utc).timestamp())]
    raw = b"TZif\0" + bytes(15) + struct.pack(">6I", 0, 0, 0, 2, 2, 8)
    raw += struct.pack(">2i", *transitions) + bytes((1, 0))
    raw += struct.pack(">iBBiBB", 3600, 0, 0, 7200, 1, 4) + b"STD\0DST\0"
    return ZoneInfo.from_file(BytesIO(raw))


class CalendarPreparationTests(unittest.TestCase):
    def test_ordinary_local_time_and_offset_mismatch(self):
        wall = datetime(2026, 12, 15, 13)
        zone = timezone(timedelta(hours=3))
        self.assertEqual(probe.local_instant(wall, zone), datetime(2026, 12, 15, 10, tzinfo=timezone.utc))
        with self.assertRaises(ValueError):
            probe.local_instant(wall, zone, offset=timedelta(hours=2))

    def test_nonexistent_time_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "nonexistent"):
            probe.local_instant(datetime(2026, 3, 29, 2, 30), fixture_zone())

    def test_ambiguous_time_requires_explicit_offset(self):
        wall = datetime(2026, 10, 25, 2, 30)
        zone = fixture_zone()
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            probe.local_instant(wall, zone)
        early = probe.local_instant(wall, zone, offset=timedelta(hours=2))
        late = probe.local_instant(wall, zone, offset=timedelta(hours=1))
        self.assertEqual(late - early, timedelta(hours=1))

    def test_all_day_exclusive_end_spans_dst(self):
        for start, end, hours in ((date(2026, 3, 29), date(2026, 3, 30), 23),
                                  (date(2026, 10, 25), date(2026, 10, 26), 25)):
            left, right = probe.all_day_window(start, end, fixture_zone())
            self.assertEqual(right - left, timedelta(hours=hours))
        with self.assertRaises(ValueError):
            probe.all_day_window(start, start, fixture_zone())

    def test_invalid_local_input(self):
        with self.assertRaises(ValueError):
            probe.local_instant(datetime.now(timezone.utc), fixture_zone())
        with self.assertRaises(ValueError):
            probe.local_instant(datetime(2026, 12, 15), None)

    def observe(self, payload, **changes):
        fields = dict(account="account", observed_account="account", calendar="cal",
                      observed_calendar="cal", event_id="event", etag='"v1"')
        fields.update(changes)
        return probe.event_version_observation(payload, **fields)

    def event(self, **changes):
        return dict(dict(id="event", etag='"v1"', status="confirmed"), **changes)

    def test_event_version_and_cancellation_distinct(self):
        self.assertEqual(self.observe(self.event()), "same_version_observed")
        self.assertEqual(self.observe(self.event(etag='"v2"')), "changed_version_observed")
        self.assertEqual(self.observe(self.event(status="cancelled")), "cancelled_observed")

    def test_wrong_account_calendar_event_or_missing_version_unknown(self):
        self.assertEqual(self.observe(self.event(), observed_account="other"), "unknown")
        self.assertEqual(self.observe(self.event(), observed_calendar="other"), "unknown")
        for payload in (None, {}, self.event(id="other"), self.event(etag=""), self.event(status="other")):
            self.assertEqual(self.observe(payload), "unknown")
