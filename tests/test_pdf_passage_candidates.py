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


    def test_long_line_does_not_hide_the_short_source_clause_below_it(self):
        page = ("Background sentence. " * 25 + "\nInspect the discharge pressure gauge\n"
                "on KXR-628 before operation.\nEnd of section.")
        found = find_pdf_passages(self.selected, ("discharge pressure gauge",),
                                  required=("KXR-628",), read_pages=lambda _: (page,))
        self.assertEqual(len(found), 1)
        self.assertIn("Inspect the discharge pressure gauge on KXR-628 before operation.",
                      found[0].match.quote)
        self.assertIn(found[0].match.quote, " ".join(read_document_preview(found[0]).split()))
        self.assertNotIn("Background sentence", found[0].match.quote)

    def test_spaced_query_uses_dominant_compound_in_selected_pdf(self):
        pages = (
            "Feed water pump maintenance training at building A.",
            "Water pump maintenance training at building B.",
            "Feed pump maintenance training at building C.",
            "Pump maintenance training at building D.",
            "Feedwater pumps maintenance training.\nFeedwater feedwater feedwater.",
            "Feedwater routing. Feedwater line. Feedwater supply.",
        )
        found = find_pdf_passages(self.selected, ("feed water pump maintenance training",),
                                  read_pages=lambda _: pages)
        self.assertEqual(found[0].match.page, 5)
        self.assertIn("Feedwater pumps maintenance training.", found[0].match.quote)

    def test_spaced_query_keeps_words_when_document_uses_both_forms(self):
        pages = (
            "Feed water quality and maintenance training.",
            "Feedwater routing is different.",
        )
        found = find_pdf_passages(self.selected, ("feed water quality maintenance",),
                                  read_pages=lambda _: pages)
        self.assertEqual(found[0].match.page, 1)

    def test_desktop_applies_local_passages_via_existing_selected_read(self):
        from unittest.mock import Mock, patch
        from jarvis.desktop_session import DesktopSession
        from jarvis.file_documents import LocalStructuredPreview, SelectedPdfSearch
        from jarvis.windows_worker import READ_SELECTED_TEXT

        desktop = DesktopSession(Mock(), structured_preview=LocalStructuredPreview(
            decode=Mock(), pdf_folder_index=lambda _: ("Inspect pressure gauge on ZXQ-410.",)))
        submitted = []
        def submit(path, operation, observe):
            self.assertEqual(operation, READ_SELECTED_TEXT)
            item = observe(path)
            self.assertIs(type(item), SelectedPdfSearch)
            submitted.append(item.read())
            return True
        with patch.object(desktop, "_submit_document_read", side_effect=submit):
            self.assertTrue(desktop._submit_pdf_passages(self.path, ("pressure gauge",), required=("ZXQ-410",)))
            self.assertTrue(desktop._submit_pdf_passages(self.path, ("pressure gauge",), required=("ZXQ-411",)))
        self.assertIn("Sayfa 1", submitted[0])
        self.assertIn("Inspect pressure gauge on ZXQ-410.", submitted[0])
        self.assertIn("kesin", submitted[0].lower())
        self.assertNotIn("Inspect pressure gauge", submitted[1])
        self.assertIn("bulunamad", submitted[1])
