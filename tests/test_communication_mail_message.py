import base64
from email.message import EmailMessage
import unittest

from scripts.communication_preparation.mail_message import (
    gmail_plain_message, graph_plain_message, matches_claimed_from,
)


class MailMessageTests(unittest.TestCase):
    def gmail(self, raw, **kwargs):
        payload = {"id": "m", "raw": base64.urlsafe_b64encode(raw).decode("ascii")}
        return gmail_plain_message(payload, "account", "m", max_bytes=kwargs.get("max_bytes", 10000))

    def test_plain_body_and_claimed_from_not_display_name(self):
        message = self.gmail(b"From: Ali <ali@example.invalid>\r\nSubject: Test\r\n\r\nprivate body")
        self.assertTrue(matches_claimed_from(message, "ali@EXAMPLE.INVALID"))
        self.assertFalse(matches_claimed_from(message, "other@example.invalid"))
        self.assertFalse(matches_claimed_from(message, "ALI@example.invalid"))
        self.assertNotIn("private body", repr(message))
        self.assertEqual(message.text, "private body")

    def test_duplicate_or_multiple_from_rejected(self):
        for headers in (b"From: a@example.invalid\r\nFrom: b@example.invalid",
                        b"From: a@example.invalid, b@example.invalid"):
            with self.assertRaises(ValueError):
                self.gmail(headers + b"\r\n\r\ntext")

    def test_attached_text_not_main_body(self):
        message = EmailMessage()
        message["From"] = "a@example.invalid"
        message.set_content("main text")
        message.add_attachment("attachment secret", filename="x.txt")
        observed = self.gmail(message.as_bytes())
        self.assertIn("main text", observed.text)
        self.assertNotIn("attachment secret", observed.text)

    def test_html_only_and_oversized_rejected(self):
        message = EmailMessage()
        message["From"] = "a@example.invalid"
        message.set_content("<b>text</b>", subtype="html")
        with self.assertRaisesRegex(ValueError, "plain_body_unavailable"):
            self.gmail(message.as_bytes())
        with self.assertRaises(ValueError):
            self.gmail(message.as_bytes(), max_bytes=1)

    def graph(self, **changes):
        payload = {"id": "m", "from": {"emailAddress": {"name": "Ali", "address": "a@example.invalid"}},
                   "body": {"contentType": "text", "content": "private text"}, "subject": "test"}
        payload.update(changes)
        return graph_plain_message(payload, "account", "m", max_bytes=100)

    def test_graph_plain_and_exact_address(self):
        message = self.graph()
        self.assertTrue(matches_claimed_from(message, "a@example.invalid"))
        self.assertFalse(matches_claimed_from(message, "aa@example.invalid"))
        self.assertNotIn("private text", repr(message))

    def test_graph_wrong_identity_or_html_not_readable(self):
        for changes in ({"id": "wrong"}, {"body": {"contentType": "html", "content": "<b>x</b>"}},
                        {"body": {"contentType": "text", "content": "x" * 101}}):
            with self.assertRaises(ValueError):
                self.graph(**changes)

    def test_graph_digest_binds_claimed_sender_subject_and_body(self):
        original = self.graph()
        for changes in ({"from": {"emailAddress": {"address": "b@example.invalid"}}},
                        {"subject": "changed"}, {"body": {"contentType": "text", "content": "changed"}}):
            with self.subTest(changes=changes):
                self.assertNotEqual(original.digest, self.graph(**changes).digest)
        self.assertEqual(original.digest, self.graph().digest)
