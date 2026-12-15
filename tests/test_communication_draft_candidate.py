import base64
from hashlib import sha256
import importlib.util
from pathlib import Path
import unittest

source = Path(__file__).resolve().parents[1] / "scripts/communication_preparation/draft_candidate.py"
spec = importlib.util.spec_from_file_location("draft_candidate", source)
draft = importlib.util.module_from_spec(spec)
spec.loader.exec_module(draft)


class DraftPreparationTests(unittest.TestCase):
    raw = b"To: test@example.invalid\r\nSubject: Test\r\n\r\nExample"
    digest = sha256(raw).hexdigest()

    def payload(self, **changes):
        message = dict(id="message-v1", labelIds=["DRAFT"], raw=base64.urlsafe_b64encode(self.raw).decode())
        message.update(changes)
        return {"id": "draft-1", "message": message}

    def observe(self, payload, **changes):
        fields = dict(mailbox="account", observed_mailbox="account", draft_id="draft-1",
                      message_id="message-v1", expected_digest=self.digest, max_bytes=len(self.raw))
        fields.update(changes)
        return draft.draft_observation(payload, **fields)

    def test_exact_draft_version_is_only_an_observation(self):
        self.assertEqual(self.observe(self.payload()), "same_version_observed")

    def test_same_draft_id_with_replaced_message_is_changed(self):
        self.assertEqual(self.observe(self.payload(id="message-v2")), "changed_version_observed")

    def test_same_id_with_changed_mime_is_changed(self):
        raw = self.raw.replace(b"test@", b"else@")
        self.assertEqual(self.observe(self.payload(raw=base64.urlsafe_b64encode(raw).decode())),
                         "changed_content_observed")

    def test_wrong_account_or_draft_is_unknown(self):
        self.assertEqual(self.observe(self.payload(), observed_mailbox="other"), "unknown")
        self.assertEqual(self.observe(self.payload(), draft_id="other"), "unknown")

    def test_sent_or_missing_draft_label_is_unknown(self):
        for labels in ([], ["SENT"], ["DRAFT", "SENT"], "DRAFT"):
            self.assertEqual(self.observe(self.payload(labelIds=labels)), "unknown")

    def test_bad_raw_and_budget_are_unknown(self):
        for raw in ("!", "YQ===", "", None):
            self.assertEqual(self.observe(self.payload(raw=raw)), "unknown")
        self.assertEqual(self.observe(self.payload(), max_bytes=len(self.raw)-1), "unknown")
