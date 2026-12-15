"""Synthetic signed events and sent-item evidence; no live service."""
import hashlib
import hmac
import importlib.util
import json
from pathlib import Path
import unittest

_SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "communication_preparation" / "status_candidate.py"
_SPEC = importlib.util.spec_from_file_location("communication_status_candidate", _SOURCE)
probe = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(probe)


class StatusCandidateTests(unittest.TestCase):
    secret = b"fixture-only"
    ids = dict(business="b", phone="p", peer="r", message="m")

    def status(self, state, **changes):
        return dict({"id": "m", "recipient_id": "r", "status": state, "timestamp": "1797339000"}, **changes)

    def envelope(self, statuses, *, business="b", phone="p"):
        return {"object": "whatsapp_business_account", "entry": [{"id": business, "changes": [
            {"field": "messages", "value": {"messaging_product": "whatsapp", "metadata": {"phone_number_id": phone},
                                           "statuses": statuses}}]}]}

    def observe(self, payload, *, signature=None, **bounds):
        raw = payload if type(payload) is bytes else json.dumps(payload).encode()
        if signature is None:
            signature = "sha256=" + hmac.new(self.secret, raw, hashlib.sha256).hexdigest()
        window = dict(not_before=1797338990, observed_at=1797339010)
        window.update(bounds)
        return probe.whatsapp_status_observations(raw, signature, self.secret, **self.ids, **window)

    def test_signature_and_raw_body_are_bound(self):
        payload = self.envelope([self.status("read")])
        raw = json.dumps(payload).encode()
        signed = "sha256=" + hmac.new(self.secret, raw, hashlib.sha256).hexdigest()
        self.assertEqual(self.observe(raw, signature=signed), {"read"})
        self.assertEqual(self.observe(raw + b" ", signature=signed), set())
        self.assertEqual(self.observe(raw, signature="\u015f"), set())

    def test_wrong_business_phone_recipient_and_message_are_ignored(self):
        for payload in (self.envelope([self.status("read")], business="other"),
                        self.envelope([self.status("read")], phone="other"),
                        self.envelope([self.status("read", recipient_id="other")]),
                        self.envelope([self.status("read", id="other")])):
            self.assertEqual(self.observe(payload), set())

    def test_order_and_duplicates_do_not_downgrade(self):
        states = self.observe(self.envelope([self.status(x) for x in ("read", "sent", "delivered", "sent")]))
        self.assertEqual(probe.summarize_whatsapp_observations(states), "read_observed")

    def test_failure_conflicts_are_not_success(self):
        for states, expected in ((frozenset({"failed"}), "failure_observed"),
                                 (frozenset({"failed", "read"}), "unknown"),
                                 (frozenset(), "unknown")):
            self.assertEqual(probe.summarize_whatsapp_observations(states), expected)

    def test_malformed_or_unsupported_events_do_not_upgrade(self):
        states = [self.status("read", timestamp="bad"), self.status("deleted"), self.status([]), None]
        self.assertEqual(self.observe(self.envelope(states)), set())
        self.assertEqual(self.observe(b'{"object":"x","object":"whatsapp_business_account"}'), set())
        self.assertEqual(self.observe(b"\xff"), set())

    def outlook(self, payload, **overrides):
        fields = dict(mailbox="acct", observed_mailbox="acct", immutable_id="draft-id", sent_folder="sent-id",
                      not_before="2026-12-15T13:00:00+03:00", not_after="2026-12-15T10:05:00Z")
        fields.update(overrides)
        return probe.outlook_sent_observation(payload, **fields)

    def sent(self, **changes):
        return dict({"id": "draft-id", "parentFolderId": "sent-id", "isDraft": False,
                     "sentDateTime": "2026-12-15T10:01:00Z"}, **changes)

    def test_outlook_same_immutable_id_and_sent_folder_only(self):
        self.assertEqual(self.outlook(self.sent()), "sent_copy_observed")
        self.assertEqual(self.outlook(self.sent(), observed_mailbox="other"), "unknown")
        for changes in ({"id": "DRAFT-ID"}, {"parentFolderId": "drafts"}, {"isDraft": True}, {"isDraft": 0}):
            self.assertEqual(self.outlook(self.sent(**changes)), "unknown")

    def test_outlook_missing_old_or_future_copy_is_unknown(self):
        for payload in (None, {}, self.sent(sentDateTime="2026-12-15T09:59:59Z"),
                        self.sent(sentDateTime="2026-12-15T10:05:01Z"),
                        self.sent(sentDateTime="2026-12-15T10:01:00")):
            self.assertEqual(self.outlook(payload), "unknown")

    def test_signed_status_without_attempt_window_is_unknown(self):
        raw = json.dumps(self.envelope([self.status("read", timestamp="1")])).encode()
        signed = "sha256=" + hmac.new(self.secret, raw, hashlib.sha256).hexdigest()
        self.assertEqual(probe.whatsapp_status_observations(raw, signed, self.secret, **self.ids), set())

    def test_signed_status_outside_attempt_window_is_unknown(self):
        for stamp in ("1", "1797338989", "1797339011"):
            self.assertEqual(self.observe(self.envelope([self.status("read", timestamp=stamp)])), set())
        for stamp in ("1797338990", "1797339010"):
            self.assertEqual(self.observe(self.envelope([self.status("delivered", timestamp=stamp)])), {"delivered"})

    def test_invalid_attempt_bounds_are_unknown(self):
        payload = self.envelope([self.status("read")])
        for bounds in ({"not_before": None}, {"not_before": True}, {"observed_at": "1797339010"},
                       {"not_before": 1797339020}, {"not_before": 0}):
            self.assertEqual(self.observe(payload, **bounds), set())

    def test_stale_read_does_not_upgrade_fresh_sent(self):
        payload = self.envelope([self.status("read", timestamp="1"), self.status("sent")])
        self.assertEqual(probe.summarize_whatsapp_observations(self.observe(payload)), "sent_observed")
