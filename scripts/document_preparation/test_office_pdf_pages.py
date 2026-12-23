"""The isolated page-count proof must not depend on text extraction."""
from pathlib import Path
import unittest
from unittest.mock import patch

from jarvis.file_documents import FileObservationError
from jarvis.document_runtime import wasm_preview_session as preview


class OfficePdfPagesTests(unittest.TestCase):
    def test_bounded_source_bound_count_not_text_search(self):
        lab = Path("fake-lab")
        data = b"%PDF-1.7\nfixture"
        with patch.object(preview, "_fixture_runtime", return_value=(lab / "node.exe", lab / "assets")), \
                patch.object(preview, "_preview_rows", return_value=(
                    [{"location": "document:pages", "text": "200", "kind": "text"}], [])) as read:
            self.assertEqual(preview.office_pdf_page_count(lab, data), 200)
            read.assert_called_once_with(lab / "node.exe", lab / "assets", "pdf", data, ("pages",),
                                         appcontainer_profile="Jarvis.Readers.Fixture",
                                         approved_root=lab / "approved")

    def test_wrong_or_excessive_receipt_is_rejected(self):
        for value, flags in (("0", []), ("201", []), ("01", []), ("2", ["unsearched:1"])):
            with self.subTest(value=value, flags=flags), \
                    patch.object(preview, "_fixture_runtime", return_value=(None, None)), \
                    patch.object(preview, "_preview_rows", return_value=(
                        [{"location": "document:pages", "text": value, "kind": "text"}], flags)):
                with self.assertRaises(FileObservationError):
                    preview.office_pdf_page_count(Path("fake-lab"), b"%PDF-1.7\nfixture")
