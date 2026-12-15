"""Synthetic transport tests, not live Gmail or stage acceptance."""
from datetime import datetime
from hashlib import sha256
import importlib.util
from pathlib import Path
import sys
import unittest

_SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "communication_preparation" / "gmail_read_candidate.py"
_SPEC = importlib.util.spec_from_file_location("communication_gmail_candidate", _SOURCE)
module = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = module
_SPEC.loader.exec_module(module)


class GmailPreparationTests(unittest.TestCase):
    root = "/gmail/v1/users/test%40example.invalid"
    account = {"emailAddress": "test@example.invalid"}
    start = datetime.fromisoformat("2026-12-15T00:00:00+03:00")
    end = datetime.fromisoformat("2026-12-16T00:00:00+03:00")

    def candidate(self, responses):
        calls = []
        responses = iter(responses)
        def get(path, params):
            calls.append((path, params))
            return next(responses)
        return module.GmailReadCandidate(get, self.account["emailAddress"]), calls

    def test_wrong_account_stops_before_search(self):
        reader, calls = self.candidate([{"emailAddress": "wrong@example.invalid"}])
        with self.assertRaisesRegex(module.EvidenceError, "mailbox_mismatch"):
            reader.search_window(self.start, self.end, max_pages=1)
        self.assertEqual(calls, [(self.root + "/profile", {})])

    def test_requires_explicit_mailbox(self):
        with self.assertRaises(module.EvidenceError):
            module.GmailReadCandidate(None, "me")

    def test_exact_local_window_and_pagination(self):
        left, right = (int(x.timestamp() * 1000) for x in (self.start, self.end))
        def item(mid):
            return {"id": mid, "threadId": "t" + mid}
        def message(mid, millis):
            return dict(item(mid), internalDate=str(millis))
        reader, calls = self.candidate([
            self.account, {"messages": [item("a"), item("b")], "nextPageToken": "next"},
            {"messages": [item("b"), item("c"), item("d")]},
            message("a", left - 1), message("b", left), message("c", right - 1),
            message("d", right), self.account])
        found = reader.search_window(self.start, self.end, max_pages=2)
        self.assertEqual([x.message_id for x in found], ["b", "c"])
        self.assertEqual(calls[1][1]["q"], f"after:{left // 1000 - 1} before:{right // 1000 + 1}")
        self.assertEqual(calls[2][1]["pageToken"], "next")
        self.assertEqual(len(calls), 8)

    def test_pagination_limit_or_repeated_token_never_returns_complete(self):
        page = {"messages": [], "nextPageToken": "next"}
        for responses, limit, error in (([page], 1, "pagination_incomplete"),
                                        ([page, page], 2, "repeated_page_token")):
            reader, _ = self.candidate([self.account, *responses])
            with self.assertRaisesRegex(module.EvidenceError, error):
                reader.search_window(self.start, self.end, max_pages=limit)

    def test_missing_or_changed_message_identity_is_not_empty_success(self):
        page = {"messages": [{"id": "m", "threadId": "t"}]}
        for response, error in (({"id": "other"}, "message_identity_mismatch"),
                                ({"id": "m", "threadId": "other"}, "thread_identity_mismatch"),
                                ({"id": "m", "threadId": "t"}, "invalid_internal_date")):
            reader, _ = self.candidate([self.account, page, response])
            with self.assertRaisesRegex(module.EvidenceError, error):
                reader.search_window(self.start, self.end, max_pages=1)

    def test_account_rechecked_before_return(self):
        reader, _ = self.candidate([self.account, {"resultSizeEstimate": 0}, {"emailAddress": "wrong@example.invalid"}])
        with self.assertRaisesRegex(module.EvidenceError, "mailbox_mismatch"):
            reader.search_window(self.start, self.end, max_pages=1)

    def message(self, body, *, duplicate=False):
        part = {"partId": "1", "filename": "../untrusted.pdf", "mimeType": "application/pdf", "body": body}
        return {"id": "m", "payload": {"parts": [part, part] if duplicate else [part]}}

    def test_inline_attachment_is_bytes_not_a_path(self):
        reader, calls = self.candidate([self.account, self.message({"size": 2, "data": "-_8"}), self.account])
        result = reader.attachment("m", "1", max_bytes=2)
        self.assertEqual(result.content, b"\xfb\xff")
        self.assertEqual(result.digest, sha256(result.content).hexdigest())
        self.assertEqual(result.filename, "../untrusted.pdf")
        self.assertEqual(result.message_id, "m")
        self.assertNotIn("untrusted", repr(result))
        self.assertEqual(len(calls), 3)

    def test_external_attachment_uses_exact_message_and_part_identity(self):
        reader, calls = self.candidate([self.account, self.message({"size": 2, "attachmentId": "opaque/a"}),
                                        {"size": 2, "data": "-_8="}, self.account])
        result = reader.attachment("m", "1", max_bytes=2)
        self.assertEqual(result.attachment_id, "opaque/a")
        self.assertEqual(calls[2][0], self.root + "/messages/m/attachments/opaque%2Fa")

    def test_duplicate_part_and_budget_prevent_attachment_download(self):
        body = {"size": 2, "attachmentId": "a"}
        for message, limit, error in ((self.message(body, duplicate=True), 2, "attachment_part_not_unique"),
                                      (self.message(body), 1, "attachment_budget_exceeded")):
            reader, calls = self.candidate([self.account, message])
            with self.assertRaisesRegex(module.EvidenceError, error):
                reader.attachment("m", "1", max_bytes=limit)
            self.assertEqual(len(calls), 2)

    def test_bad_attachment_data_never_reaches_file_owner(self):
        for data in ("+/8=", "-_9", "-_8==", "!", "YQ", None):
            reader, _ = self.candidate([self.account, self.message({"size": 2, "data": data})])
            with self.assertRaises(module.EvidenceError):
                reader.attachment("m", "1", max_bytes=2)

    def test_external_attachment_size_or_identity_mismatch(self):
        for response in ({"size": 1, "data": "YQ"}, {"size": 2, "data": "-_8", "attachmentId": "other"}):
            reader, _ = self.candidate([self.account, self.message({"size": 2, "attachmentId": "a"}), response])
            with self.assertRaises(module.EvidenceError):
                reader.attachment("m", "1", max_bytes=2)

    def test_invalid_page_is_not_empty_success(self):
        for page in ({}, {"error": {"code": 403}}, {"resultSizeEstimate": 3}):
            reader, _ = self.candidate([self.account, page])
            with self.assertRaises(module.EvidenceError):
                reader.search_window(self.start, self.end, max_pages=1)

    def test_root_attachment_part_can_have_empty_id(self):
        payload = {"partId": "", "filename": "root.pdf", "mimeType": "application/pdf",
                   "body": {"size": 1, "data": "YQ"}}
        reader, _ = self.candidate([self.account, {"id": "m", "payload": payload}, self.account])
        self.assertEqual(reader.attachment("m", "", max_bytes=1).content, b"a")

    def test_naive_date_does_not_start_read(self):
        reader, calls = self.candidate([])
        with self.assertRaisesRegex(module.EvidenceError, "explicit_time_offset_required"):
            reader.search_window(self.start.replace(tzinfo=None), self.end, max_pages=1)
        self.assertEqual(calls, [])
