"""Contradictory response and precision regressions; no live transport."""
import hashlib
import hmac
import json
import unittest

from scripts.communication_preparation import evidence_probe, status_candidate
from scripts.communication_preparation.provider_evidence import successful_object, utc_instant


class ProviderEvidenceTests(unittest.TestCase):
    def test_top_level_and_nested_calendar_errors_are_unknown(self):
        start, end = "2026-12-15T10:00:00Z", "2026-12-15T11:00:00Z"
        calendar = {"timeMin": start, "timeMax": end, "calendars": {"cal": {"busy": []}}}
        for error in ({"error": {"code": 503}}, {"error_code": 503}, {"errors": ["failed"]}, {"ok": False}):
            self.assertEqual(evidence_probe.google_freebusy_observation(dict(calendar, **error), ("cal",), start, end), "unknown")
            nested = dict(calendar, calendars={"cal": dict(busy=[], **error)})
            self.assertEqual(evidence_probe.google_freebusy_observation(nested, ("cal",), start, end), "unknown")
        self.assertEqual(evidence_probe.google_freebusy_observation(calendar, ("cal",), start, end), "no_conflict_observed")

    def test_telegram_error_at_each_boundary_cannot_be_success(self):
        for error in ({"error_code": 400}, {"error": "failed"}, {"errors": ["failed"]}):
            chat = {"id": 42}
            result = {"message_id": 1, "chat": chat}
            for payload in (dict(ok=True, result=result, **error),
                            dict(ok=True, result=dict(result, **error)),
                            dict(ok=True, result=dict(result, chat=dict(chat, **error)))):
                self.assertEqual(evidence_probe.submission_observation("telegram_bot", 200, payload, expected_peer=42), "unknown")
        self.assertEqual(evidence_probe.submission_observation("telegram_bot", 200, {"ok": True, "result": result}, expected_peer=42), "submission_with_peer_and_identity")

    def test_outlook_202_requires_absent_body(self):
        for body in ({}, [], "", "unexpected", {"id": "x"}, {"error": "failed"}, False, 0):
            self.assertEqual(evidence_probe.submission_observation("outlook", 202, body), "unknown")
        self.assertEqual(evidence_probe.submission_observation("outlook", 202, None), "accepted_without_identity")

    def sent(self, **changes):
        payload = dict(id="draft", parentFolderId="sent", isDraft=False, sentDateTime="2026-12-15T10:01:00Z")
        payload.update(changes)
        return status_candidate.outlook_sent_observation(payload, mailbox="account", observed_mailbox="account", immutable_id="draft", sent_folder="sent", not_before="2026-12-15T10:00:00Z", not_after="2026-12-15T10:05:00Z")

    def test_outlook_error_cannot_be_sent_copy(self):
        for error in ({"error": {"code": "failed"}}, {"error_code": 500}, {"errors": ["failed"]}, {"ok": False}):
            self.assertEqual(self.sent(**error), "unknown")
        self.assertEqual(self.sent(), "sent_copy_observed")

    def test_outlook_invalid_time_and_precision(self):
        for value in ("20261215T100100Z", "2026-12-15T10:01Z", "2026-12-15T10:01:00+0000", "2026-12-15T10:01:00+00:60", "2026-12-15T10:01:00.0000001Z"):
            self.assertEqual(self.sent(sentDateTime=value), "unknown")
        self.assertEqual(self.sent(sentDateTime="2026-12-15T10:01:00.1234560Z"), "sent_copy_observed")
        with self.assertRaises(ValueError):
            utc_instant("2026-12-15T10:01:00.1234560Z")

    def test_whatsapp_failed_status_keeps_error_details_but_positive_does_not(self):
        secret = b"fixture"
        def observe(state):
            value = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": "p"}, "statuses": [{"id": "m", "recipient_id": "r", "status": state, "timestamp": "100", "errors": [{"code": 1}]}]}
            raw = json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "b", "changes": [{"field": "messages", "value": value}]}]}).encode()
            sig = "sha256=" + hmac.new(secret, raw, hashlib.sha256).hexdigest()
            return status_candidate.whatsapp_status_observations(raw, sig, secret, business="b", phone="p", peer="r", message="m", not_before=99, observed_at=101)
        self.assertEqual(observe("read"), frozenset())
        self.assertEqual(observe("failed"), frozenset({"failed"}))

    def test_shared_object_rejects_contradictory_shape(self):
        for value in (None, [], {"error": None}, {"error_code": 0}, {"errors": None}, {"ok": 1}):
            self.assertFalse(successful_object(value))
        self.assertTrue(successful_object({"errors": [], "ok": True}))
