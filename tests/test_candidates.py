"""Observed references: a model must select an observed candidate, never invent one."""

from datetime import datetime, timedelta, timezone
import unittest
from uuid import uuid4

from jarvis.candidates import (
    Candidate, CandidateKind, CandidateSnapshot, Resolution, resolve_reference,
)
from jarvis.request import ContextReference


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.file = Candidate(CandidateKind.SELECTED_FILE, "file-1", "rapor.docx", "ui_selection")
        self.person = Candidate(CandidateKind.PERSON, "person-1", "Ali", "contacts")
        self.snapshot = CandidateSnapshot("local", "default", self.now, (self.file, self.person))

    def test_observed_candidates_are_the_only_accepted_references(self):
        self.assertEqual(self.snapshot.references(),
                         (self.file.reference(), self.person.reference()))
        self.assertEqual(resolve_reference(self.file.reference(), self.snapshot).status,
                         Resolution.RESOLVED)
        self.assertNotIn("rapor", repr(self.file))
        self.assertNotIn("Ali", repr(self.snapshot))

    def test_unknown_or_wrong_identity_never_becomes_a_reference(self):
        invented = ContextReference("selected_file", "file-999")
        wrong = ContextReference("application", "file-1")
        # A same-kind but unknown id is ambiguous, not silently the only file.
        self.assertEqual(resolve_reference(invented, self.snapshot).status, Resolution.AMBIGUOUS)
        self.assertIsNone(resolve_reference(invented, self.snapshot).reference)
        self.assertEqual(resolve_reference(wrong, self.snapshot).status, Resolution.NOT_FOUND)
        self.assertIsNone(resolve_reference(wrong, self.snapshot).reference)

    def test_one_candidate_is_still_not_selected_without_an_explicit_reference(self):
        single = CandidateSnapshot("local", "default", self.now, (self.file,))
        self.assertEqual(single.references(), (self.file.reference(),))
        self.assertEqual(resolve_reference(single.references()[0], single).status, Resolution.RESOLVED)
        self.assertEqual(single.of(CandidateKind.PERSON), ())

    def test_bad_snapshots_are_rejected(self):
        with self.assertRaises(ValueError):
            CandidateSnapshot("local", "default", datetime.now(), (self.file,))
        with self.assertRaises(ValueError):
            CandidateSnapshot("local", "default", self.now, (self.file, self.file))
        with self.assertRaises(ValueError):
            Candidate(CandidateKind.SELECTED_FILE, "f", "x", "ui", 0)
        with self.assertRaises(ValueError):
            resolve_reference(ContextReference("selected_file", "f"), None)


if __name__ == "__main__":
    unittest.main()
