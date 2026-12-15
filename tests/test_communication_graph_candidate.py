import importlib.util
from pathlib import Path
import unittest

source = Path(__file__).resolve().parents[1] / "scripts/communication_preparation/graph_read_candidate.py"
spec = importlib.util.spec_from_file_location("graph_candidate", source)
graph = importlib.util.module_from_spec(spec)
spec.loader.exec_module(graph)


class GraphPreparationTests(unittest.TestCase):
    account = {"id": "account"}
    start = "2026-12-15T13:00:00+03:00"
    end = "2026-12-15T14:00:00+03:00"
    next_url = graph.ROOT + "/messages?$skiptoken=opaque"

    def reader(self, *responses):
        calls, queue = [], iter(responses)
        def get(url, headers):
            calls.append((url, headers))
            return next(queue)
        return graph.GraphReadCandidate(get, "account"), calls

    def search(self, reader, pages=2):
        return reader.search_window(self.start, self.end, max_pages=pages)

    def item(self, mid, time):
        return {"id": mid, "receivedDateTime": time}

    def test_account_mismatch_stops_before_read(self):
        reader, calls = self.reader({"id": "other"})
        with self.assertRaisesRegex(ValueError, "account_mismatch"):
            self.search(reader)
        self.assertEqual(len(calls), 1)

    def test_pagination_exact_window_and_immutable_header(self):
        a = self.item("a", "2026-12-15T10:00:00Z")
        b = self.item("b", "2026-12-15T11:00:00Z")
        reader, calls = self.reader(self.account, {"value": [a], "@odata.nextLink": self.next_url},
                                    {"value": [a, b]}, self.account)
        self.assertEqual([mid for mid, _ in self.search(reader)], ["a"])
        self.assertEqual(calls[2][0], self.next_url)
        self.assertTrue(all(h == {"Prefer": graph.PREFER} for _, h in calls))

    def test_next_link_cannot_change_origin_or_mailbox(self):
        for url in ("https://other.invalid/v1.0/me/messages?q=x", "https://graph.microsoft.com@other.invalid/v1.0/me/messages?q=x",
                    graph.ORIGIN + "/v1.0/users/other/messages?q=x", self.next_url + "#fragment"):
            reader, calls = self.reader(self.account, {"value": [], "@odata.nextLink": url})
            with self.assertRaisesRegex(ValueError, "invalid_next_link"):
                self.search(reader)
            self.assertEqual(len(calls), 2)

    def test_incomplete_and_repeating_pages_fail(self):
        page = {"value": [], "@odata.nextLink": self.next_url}
        reader, _ = self.reader(self.account, page)
        with self.assertRaisesRegex(ValueError, "pagination_incomplete"):
            self.search(reader, 1)
        reader, _ = self.reader(self.account, page, page)
        with self.assertRaisesRegex(ValueError, "repeated_next_link"):
            self.search(reader, 3)

    def file(self, **changes):
        return dict({"id": "a", "@odata.type": "#microsoft.graph.fileAttachment", "name": "../x.pdf",
                     "contentType": "application/pdf", "size": 1, "contentBytes": "YQ=="}, **changes)

    def test_attachment_returns_bytes_without_path_or_link_fetch(self):
        reader, calls = self.reader(self.account, {"id": "m"}, self.file(), self.account)
        result = reader.attachment("m", "a", max_bytes=1)
        self.assertEqual(result.content, b"a")
        self.assertEqual(result.filename, "../x.pdf")
        self.assertEqual(result.provider, "outlook")
        self.assertIsNone(result.part_id)
        self.assertNotIn("../x.pdf", repr(result))
        self.assertEqual(len(calls), 4)

    def test_wrong_message_and_unsupported_attachment_fail(self):
        reader, calls = self.reader(self.account, {"id": "other"})
        with self.assertRaisesRegex(ValueError, "message_mismatch"):
            reader.attachment("m", "a", max_bytes=1)
        self.assertEqual(len(calls), 2)
        for item in (self.file(id="other"), self.file(**{"@odata.type": "#microsoft.graph.referenceAttachment"}),
                     self.file(contentBytes="YR=="), self.file(size=2)):
            reader, _ = self.reader(self.account, {"id": "m"}, item)
            with self.assertRaises(ValueError):
                reader.attachment("m", "a", max_bytes=1)

    def test_changed_duplicate_message_rejected(self):
        reader, _ = self.reader(self.account, {"value": [self.item("m", "2026-12-15T10:00:00Z"),
                                                                      self.item("m", "2026-12-15T10:30:00Z")]})
        with self.assertRaisesRegex(ValueError, "message_changed"):
            self.search(reader)
