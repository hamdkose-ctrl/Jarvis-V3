"""Offline 16.5 evidence tests; the read callback is a test double for 15."""
from dataclasses import dataclass, replace
from hashlib import sha256
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from scripts.communication_preparation.attachment_evidence import AttachmentObservation

_SOURCE = Path(__file__).resolve().parents[1] / "scripts" / "communication_preparation" / "handoff_candidate.py"
_SPEC = importlib.util.spec_from_file_location("communication_handoff_candidate", _SOURCE)
probe = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(probe)


@dataclass(frozen=True)
class Selection:
    path: Path
    size: int


class HandoffPreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        raw = b"amount\n42\n"
        self.expected = AttachmentObservation("gmail", "test@example.invalid", "message", "1",
                                              "attachment", "../untrusted.csv", "text/csv",
                                              len(raw), sha256(raw).hexdigest(), raw)
        path = Path(self.temp.name) / "trusted.csv"
        path.write_bytes(self.expected.content)
        self.selection = Selection(path, self.expected.size)
        self.calls = []

    def read(self, selection, **kwargs):
        self.calls.append(selection)
        raw = selection.path.read_bytes()
        return SimpleNamespace(source=selection, digest=sha256(raw).hexdigest(),
                               values=raw.decode().splitlines())

    def handoff(self, current=None, reader=None, budget=None):
        return probe.read_attachment_document(self.expected, current or self.expected, self.selection,
                                              read_document=reader or self.read,
                                              byte_budget=self.expected.size if budget is None else budget)

    def test_real_temporary_bytes_and_selected_source_match(self):
        doc = self.handoff()
        self.assertEqual(doc.values, ["amount", "42"])
        self.assertEqual(self.calls, [self.selection])
        self.assertEqual(list(Path(self.temp.name).iterdir()), [self.selection.path])

    def test_wrong_mailbox_message_part_or_attachment_rejected_before_read(self):
        for field in ("provider", "mailbox", "message_id", "part_id", "attachment_id", "filename", "mime_type"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "version_changed"):
                self.handoff(replace(self.expected, **{field: "other"}))
        self.assertEqual(self.calls, [])

    def test_same_identifiers_changed_content_is_not_same_attachment(self):
        raw = b"amount\n99\n"
        with self.assertRaisesRegex(ValueError, "version_changed"):
            self.handoff(replace(self.expected, content=raw, digest=sha256(raw).hexdigest()))
        with self.assertRaisesRegex(ValueError, "invalid_attachment_evidence"):
            self.handoff(replace(self.expected, content=raw))
        self.assertEqual(self.calls, [])

    def test_actual_file_changed_same_length_is_rejected(self):
        self.selection.path.write_bytes(b"amount\n99\n")
        with self.assertRaisesRegex(ValueError, "document_source_or_digest_mismatch"):
            self.handoff()

    def test_identical_bytes_under_other_selection_are_not_proof(self):
        other = Path(self.temp.name) / "other.csv"
        other.write_bytes(self.expected.content)
        with self.assertRaisesRegex(ValueError, "document_source_or_digest_mismatch"):
            self.handoff(reader=lambda *a, **k: self.read(Selection(other, self.expected.size)))

    def test_budget_and_selected_size_rejected_before_read(self):
        with self.assertRaisesRegex(ValueError, "budget_mismatch"):
            self.handoff(budget=self.expected.size - 1)
        self.selection = replace(self.selection, size=0)
        with self.assertRaisesRegex(ValueError, "budget_mismatch"):
            self.handoff()
        self.assertEqual(self.calls, [])

    def test_failed_document_read_is_not_success(self):
        def fail(*a, **k):
            raise ValueError("unreadable_document")
        with self.assertRaisesRegex(ValueError, "unreadable_document"):
            self.handoff(reader=fail)
