"""Exercise every offline provider read/observation entry point, not live service."""
import base64
from datetime import datetime, timezone
from hashlib import sha256
import unittest

from scripts.communication_preparation import calendar_candidate, draft_candidate, evidence_probe
from scripts.communication_preparation.gmail_read_candidate import GmailReadCandidate
from scripts.communication_preparation.graph_read_candidate import GraphReadCandidate
from scripts.communication_preparation.mail_message import gmail_plain_message, graph_plain_message
from scripts.communication_preparation.telegram_read_candidate import TelegramReadCandidate


class BoundaryTests(unittest.TestCase):
    errors = ({"error": None}, {"errors": ["failure"]}, {"error_code": 400}, {"ok": False})
    raw = b"From: ali@example.invalid\r\nSubject: Test\r\n\r\ntext"
    encoded = base64.urlsafe_b64encode(raw).decode()
    gmail_account = {"emailAddress": "account@example.invalid"}
    graph_account = {"id": "account"}
    start = "2026-12-15T10:00:00Z"
    end = "2026-12-15T11:00:00Z"

    def reader(self, cls, account, *responses):
        queue, calls = iter(responses), []
        def call(*args):
            calls.append(args)
            return next(queue)
        return cls(call, account), calls

    def gmail(self, *responses):
        return self.reader(GmailReadCandidate, "account@example.invalid", *responses)

    def graph(self, *responses):
        return self.reader(GraphReadCandidate, "account", *responses)

    def gmail_search(self, reader):
        return reader.search_window(datetime.fromisoformat(self.start), datetime.fromisoformat(self.end), max_pages=1)

    def graph_search(self, reader):
        return reader.search_window(self.start, self.end, max_pages=1)

    def test_calendar_error_never_observes_event_version_or_cancellation(self):
        fields = dict(account="acct", observed_account="acct", calendar="cal", observed_calendar="cal", event_id="e", etag='"v"')
        for status in ("confirmed", "cancelled"):
            for error in self.errors:
                self.assertEqual(calendar_candidate.event_version_observation(dict(id="e", etag='"v"', status=status, **error), **fields), "unknown")

    def test_draft_errors_in_outer_or_inner_object_are_unknown(self):
        fields = dict(mailbox="acct", observed_mailbox="acct", draft_id="d", message_id="m", expected_digest=sha256(self.raw).hexdigest(), max_bytes=1000)
        message = dict(id="m", labelIds=["DRAFT"], raw=self.encoded)
        for error in self.errors:
            for payload in (dict(id="d", message=message, **error), dict(id="d", message=dict(message, **error))):
                self.assertEqual(draft_candidate.draft_observation(payload, **fields), "unknown")
        self.assertEqual(draft_candidate.draft_observation(dict(id="d", message=message), **fields), "same_version_observed")

    def test_gmail_send_never_confuses_draft_or_malformed_labels(self):
        for labels in (["DRAFT"], ["DRAFT", "SENT"], [], [True, "SENT"], "SENT", None):
            self.assertEqual(evidence_probe.submission_observation("gmail", 200, dict(id="m", threadId="t", labelIds=labels)), "unknown")
        self.assertEqual(evidence_probe.submission_observation("gmail", 200, dict(id="m", threadId="t", labelIds=["SENT"])), "submission_with_identity")

    def test_gmail_error_at_account_page_and_item_never_returns_data(self):
        item = {"id": "m", "threadId": "t"}
        for error in self.errors:
            for responses in ((dict(self.gmail_account, **error),), (self.gmail_account, dict(messages=[], **error)),
                              (self.gmail_account, {"messages": [dict(item, **error)]})):
                reader, calls = self.gmail(*responses, self.gmail_account, self.gmail_account)
                with self.assertRaises(ValueError):
                    self.gmail_search(reader)

    def test_graph_error_at_account_page_and_item_never_returns_data(self):
        item = {"id": "m", "receivedDateTime": self.start}
        for error in self.errors:
            for responses in ((dict(self.graph_account, **error),), (self.graph_account, dict(value=[], **error)),
                              (self.graph_account, {"value": [dict(item, **error)]})):
                reader, _ = self.graph(*responses, self.graph_account, self.graph_account)
                with self.assertRaises(ValueError):
                    self.graph_search(reader)

    def test_graph_search_uses_same_strict_time_parser(self):
        for stamp in ("20261215T100000Z", "2026-12-15T10:00Z", "2026-12-15T10:00:00+0000", "2026-12-15T10:00:00+00:60", "2026-12-15T10:00:00.0000001Z"):
            reader, _ = self.graph(self.graph_account, {"value": [{"id": "m", "receivedDateTime": stamp}]}, self.graph_account)
            with self.assertRaises(ValueError):
                self.graph_search(reader)
            reader, calls = self.graph(self.graph_account, {"value": []}, self.graph_account)
            with self.assertRaises(ValueError):
                reader.search_window(stamp, self.end, max_pages=1)
            self.assertEqual(calls, [])
        reader, _ = self.graph(self.graph_account, {"value": [{"id": "m", "receivedDateTime": "2026-12-15T10:00:00.1234560Z"}]}, self.graph_account)
        self.assertEqual(self.graph_search(reader)[0][0], "m")

    def test_gmail_nested_mime_body_error_never_reads_attachment(self):
        for error in self.errors:
            part = {"partId": "p", "filename": "x.txt", "mimeType": "text/plain", "body": {"size": 1, "data": "YQ=="}}
            for bad in (dict(part, **error), dict(part, body=dict(part["body"], **error))):
                reader, calls = self.gmail(self.gmail_account, {"id": "m", "payload": bad}, self.gmail_account)
                with self.assertRaises(ValueError):
                    reader.attachment("m", "p", max_bytes=1)
                self.assertEqual(len(calls), 2)

    def test_plain_message_wrappers_bind_account_and_id(self):
        payload = {"id": "m", "raw": self.encoded}
        reader, calls = self.gmail(self.gmail_account, payload, self.gmail_account)
        self.assertEqual(reader.plain_message("m", max_bytes=1000).text, "text")
        self.assertEqual(calls[1][1], {"format": "raw"})
        reader, _ = self.gmail(self.gmail_account, payload, {"emailAddress": "other@example.invalid"})
        with self.assertRaises(ValueError):
            reader.plain_message("m", max_bytes=1000)
        graph_payload = {"id": "m", "from": {"emailAddress": {"address": "ali@example.invalid"}}, "subject": "Test", "body": {"contentType": "text", "content": "text"}}
        reader, calls = self.graph(self.graph_account, graph_payload, self.graph_account)
        self.assertEqual(reader.plain_message("m", max_bytes=1000).text, "text")
        self.assertIn('outlook.body-content-type="text"', calls[1][1]["Prefer"])
        reader, _ = self.graph(self.graph_account, graph_payload, {"id": "other"})
        with self.assertRaises(ValueError):
            reader.plain_message("m", max_bytes=1000)

    def test_direct_plain_parsers_reject_provider_errors(self):
        for error in self.errors:
            with self.assertRaises(ValueError):
                gmail_plain_message(dict(id="m", raw=self.encoded, **error), "account", "m", max_bytes=1000)
            origin = {"emailAddress": {"address": "ali@example.invalid"}}
            body = {"contentType": "text", "content": "text"}
            payload = {"id": "m", "from": origin, "body": body, "subject": "test"}
            for bad in (dict(payload, **error), dict(payload, body=dict(body, **error)),
                        dict(payload, **{"from": dict(origin, **error)}),
                        dict(payload, **{"from": {"emailAddress": dict(origin["emailAddress"], **error)}})):
                with self.assertRaises(ValueError):
                    graph_plain_message(bad, "account", "m", max_bytes=1000)

    def test_tdlib_contradictory_response_never_returns_history(self):
        ready = {"@type": "authorizationStateReady"}
        user = {"@type": "user", "id": 11, "type": {"@type": "userTypeRegular"}}
        chat = {"@type": "chat", "id": -42, "type": {"@type": "chatTypeBasicGroup", "basic_group_id": 42}}
        content = {"@type": "messageText", "text": {"@type": "formattedText", "text": "text"}}
        item = {"@type": "message", "id": 5, "chat_id": -42, "date": 100, "content": content}
        page = {"@type": "messages", "messages": [item]}
        for error in self.errors:
            for responses in ((dict(ready, **error), user, chat, page), (ready, user, chat, dict(page, **error)),
                              (ready, user, chat, {"@type": "messages", "messages": [dict(item, **error)]}),
                              (ready, user, chat, {"@type": "messages", "messages": [dict(item, content=dict(content, **error))]})):
                queue = iter((*responses, chat, ready, user))
                reader = TelegramReadCandidate(lambda req: next(queue), 11)
                with self.assertRaises(ValueError):
                    reader.history_page(-42, peer_kind="chatTypeBasicGroup", peer_id=42)
