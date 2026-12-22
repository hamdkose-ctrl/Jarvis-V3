"""Tests for source-bound local PDF passage candidates."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from jarvis.document_discovery import find_pdf_passages
from jarvis.file_changes import read_document_preview
from jarvis.file_documents import FileObservationError, select_file


class PdfPassageCandidatesTests(TestCase):
    def setUp(self):
        self.dir = TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "spec.pdf"
        self.path.write_bytes(b"original")
        self.selected = select_file(self.path)

    def test_exact_literal_filters_near_identifiers_and_binds_original_page(self):
        pages = (
            "Inspect the pressure gauge on ZXQ-4100.",
            "Inspect the pressure gauge on ZXQ-410-B.",
            "For pressure inspection, use ZXQ-410.",
        )
        found = find_pdf_passages(self.selected, ("pressure inspection gauge",),
                                  required=("ZXQ-410",), read_pages=lambda _: pages)
        self.assertEqual([(x.match.page, x.match.quote) for x in found], [(3, pages[2])])
        self.assertIn(pages[2], read_document_preview(found[0]))
        self.path.write_bytes(b"new bytes")
        with self.assertRaisesRegex(FileObservationError, "selection_changed"):
            read_document_preview(found[0])

    def test_no_candidate_when_mandatory_code_is_missing_or_index_is_incomplete(self):
        def pages(_):
            return ("Inspect the pressure gauge on ZXQ-410-B.",)
        self.assertEqual(find_pdf_passages(self.selected, ("inspect pressure gauge",),
                                           required=("ZXQ-410",), read_pages=pages), ())
        with self.assertRaisesRegex(FileObservationError, "pdf_index_incomplete"):
            find_pdf_passages(self.selected, ("inspect pressure gauge",),
                              read_pages=lambda _: ("first", ""))

    def test_returned_candidates_keep_original_lines_and_bound_output(self):
        pages = tuple(f"Page {i}. Inspect the pressure gauge.\nDo not remove the valve."
                      for i in range(1, 8))
        found = find_pdf_passages(self.selected, ("pressure gauge inspection",), read_pages=lambda _: pages)
        self.assertEqual(len(found), 3)
        for item in found:
            self.assertEqual(item.match.quote, " ".join(pages[item.match.page - 1].split()))
            self.assertIn("Do not remove", item.match.quote)
