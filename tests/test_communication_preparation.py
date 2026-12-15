"""Offline preparation only: do not count as live service or stage acceptance."""
import importlib.util
from pathlib import Path
import unittest

_SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "communication_preparation" / "evidence_probe.py"
_SPEC = importlib.util.spec_from_file_location("communication_evidence_probe", _SOURCE)
probe = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(probe)


class CommunicationPreparationTests(unittest.TestCase):
    def test_gmail_submission_is_not_delivery(self):
        self.assertEqual(probe.submission_observation("gmail", 200, {"id": "m1", "threadId": "t1"}),
                         "submission_with_identity")
        self.assertEqual(probe.submission_observation("gmail", 200, {"id": "m1"}), "unknown")

    def test_outlook_202_is_not_a_receipt(self):
        self.assertEqual(probe.submission_observation("outlook", 202, None), "accepted_without_identity")
        self.assertEqual(probe.submission_observation("outlook", 200, {"id": "m1"}), "unknown")

    def test_telegram_peer_is_not_a_display_name(self):
        payload = {"ok": True, "result": {"message_id": 2, "chat": {"id": -42}}}
        self.assertEqual(probe.submission_observation("telegram_bot", 200, payload, expected_peer=-42),
                         "submission_with_peer_and_identity")
        for peer in (-43, "-42", None, True):
            with self.subTest(peer=peer):
                self.assertEqual(probe.submission_observation("telegram_bot", 200, payload,
                                                               expected_peer=peer), "unknown")

    def test_telegram_unusable_message_id_is_unknown(self):
        for identity in (0, -1, True, "2", None):
            payload = {"ok": True, "result": {"message_id": identity, "chat": {"id": 42}}}
            self.assertEqual(probe.submission_observation("telegram_bot", 200, payload,
                                                           expected_peer=42), "unknown")

    def test_telegram_success_flag_is_strict(self):
        payload = {"ok": 1, "result": {"message_id": 2, "chat": {"id": 42}}}
        self.assertEqual(probe.submission_observation("telegram_bot", 200, payload, expected_peer=42),
                         "unknown")

    def test_whatsapp_submission_does_not_claim_sent_or_read(self):
        payload = {"contacts": [{"wa_id": "123"}], "messages": [{"id": "wamid.example"}]}
        self.assertEqual(probe.submission_observation("whatsapp_business", 200, payload,
                                                       expected_peer="123"),
                         "submission_with_peer_and_identity")
        self.assertEqual(probe.submission_observation("whatsapp_business", 200, payload,
                                                       expected_peer="456"), "unknown")

    def test_whatsapp_missing_and_multiple_ids_are_unknown(self):
        for messages in ([], [{"id": ""}], [{"id": "a"}, {"id": "b"}], [None]):
            payload = {"contacts": [{"wa_id": "123"}], "messages": messages}
            self.assertEqual(probe.submission_observation("whatsapp_business", 200, payload,
                                                           expected_peer="123"), "unknown")

    def test_bad_status_or_payload_is_not_success(self):
        payload = {"id": "m1", "threadId": "t1"}
        for status in (0, 201, 400, 429, 500, "200", True):
            self.assertEqual(probe.submission_observation("gmail", status, payload), "unknown")
        for body in (None, [], "ok", {"id": 1, "threadId": "t1"}):
            self.assertEqual(probe.submission_observation("gmail", 200, body), "unknown")
        self.assertEqual(probe.submission_observation("unregistered", 200, payload), "unknown")

    def calendar(self, calendars, *, start="2026-12-15T09:00:00Z", end="2026-12-15T12:00:00Z"):
        return {"timeMin": start, "timeMax": end, "calendars": calendars}

    def observe(self, payload, ids=("calendar-a",), start="2026-12-15T13:00:00+03:00",
                end="2026-12-15T14:00:00+03:00"):
        return probe.google_freebusy_observation(payload, ids, start, end)

    def test_calendar_compares_actual_instants(self):
        payload = self.calendar({"calendar-a": {"busy": [
            {"start": "2026-12-15T10:30:00Z", "end": "2026-12-15T11:30:00Z"}]}})
        self.assertEqual(self.observe(payload), "conflict_observed")

    def test_calendar_adjacent_intervals_are_not_conflicts(self):
        payload = self.calendar({"calendar-a": {"busy": [
            {"start": "2026-12-15T09:30:00Z", "end": "2026-12-15T10:00:00Z"},
            {"start": "2026-12-15T11:00:00Z", "end": "2026-12-15T12:00:00Z"}]}})
        self.assertEqual(self.observe(payload), "no_conflict_observed")

    def test_calendar_missing_or_partial_data_never_means_free(self):
        for calendars in ({}, {"calendar-a": {}}, {"calendar-a": {"busy": [], "errors": [
                {"reason": "notFound"}]}}, {"calendar-a": {"busy": None}},
                {"calendar-a": {"busy": [], "errors": None}}):
            self.assertEqual(self.observe(self.calendar(calendars)), "unknown")
        self.assertEqual(self.observe(self.calendar({"calendar-a": {"busy": []}}),
                                      ("calendar-a", "calendar-b")), "unknown")

    def test_calendar_wrong_window_is_unknown(self):
        payload = self.calendar({"calendar-a": {"busy": []}}, end="2026-12-15T10:30:00Z")
        self.assertEqual(self.observe(payload), "unknown")

    def test_calendar_bad_busy_timestamp_is_unknown(self):
        for busy in ([None], [{"start": "2026-12-15T10:00:00", "end": "2026-12-15T11:00:00Z"}],
                     [{"start": "2026-12-15T11:00:00Z", "end": "2026-12-15T10:00:00Z"}]):
            self.assertEqual(self.observe(self.calendar({"calendar-a": {"busy": busy}})), "unknown")

    def test_calendar_request_requires_identity_offset_and_positive_range(self):
        payload = self.calendar({"calendar-a": {"busy": []}})
        for ids in ((), ("calendar-a", "calendar-a"), ("",)):
            with self.assertRaises(ValueError):
                self.observe(payload, ids)
        with self.assertRaises(ValueError):
            self.observe(payload, start="2026-12-15T13:00:00")
        with self.assertRaises(ValueError):
            self.observe(payload, end="2026-12-15T12:00:00+03:00")

    def test_contradictory_error_is_not_submission(self):
        self.assertEqual(probe.submission_observation("gmail", 200,
                         {"id": "m1", "threadId": "t1", "error": {"code": 403}}), "unknown")
        self.assertEqual(probe.submission_observation("outlook", 202, {"error": {"code": 500}}), "unknown")

    def test_calendar_non_rfc3339_timestamp_is_unknown(self):
        for invalid in ("20261215T090000Z", "2026-12-15T09:00Z", "2026-12-15T09:00:00+0000",
                        "2026-12-15T09:00:00+00:60", "2026-12-15T09:00:00,5Z",
                        "2026-12-15T09:00:00+00:00:01", "2026-12-15T09:00:00.0000001Z"):
            with self.subTest(invalid=invalid):
                payload = self.calendar({"calendar-a": {"busy": []}}, start=invalid)
                self.assertEqual(self.observe(payload), "unknown")
                payload = self.calendar({"calendar-a": {"busy": [{"start": invalid, "end": "2026-12-15T11:00:00Z"}]}})
                self.assertEqual(self.observe(payload), "unknown")

    def test_calendar_fraction_and_explicit_offset_preserve_boundary(self):
        payload = self.calendar({"calendar-a": {"busy": [
            {"start": "2026-12-15T12:59:59.999999+03:00", "end": "2026-12-15T13:00:00+03:00"}]}})
        self.assertEqual(self.observe(payload), "no_conflict_observed")
