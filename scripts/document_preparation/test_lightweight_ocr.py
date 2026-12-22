from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from jarvis.file_documents import FileObservationError
from pdf_fixture_search_ocr import lightweight_pdf_search


class LightweightOCRTests(TestCase):
    def test_cancelled_selection_never_starts_worker(self):
        with patch("probe_staging.temporary_reader_scope") as provision:
            result = lightweight_pdf_search(Path("unused"), Path("unused"), Mock(), "9876",
                                            full=True, cancelled=lambda: True)
            self.assertIn("Tarama durduruldu", result)
            provision.assert_not_called()

    def test_unsupported_index_does_not_start_worker(self):
        with patch("probe_staging.temporary_reader_scope") as provision:
            with self.assertRaisesRegex(FileObservationError, "ocr_index_unavailable"):
                lightweight_pdf_search(Path("unused"), Path("unused"), Mock(), "9876",
                                       full=True, index_path=Path("index.sqlite"))
            provision.assert_not_called()
