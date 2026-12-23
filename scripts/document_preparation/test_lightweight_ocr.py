from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from jarvis.document_runtime.pdf_fixture_search_ocr import lightweight_pdf_search


class LightweightOCRTests(TestCase):
    def test_cancelled_selection_never_starts_worker(self):
        with patch("jarvis.document_runtime.isolated_workspace.temporary_reader_scope") as provision:
            result = lightweight_pdf_search(Path("unused"), Path("unused"), Mock(), "9876",
                                            full=True, cancelled=lambda: True)
            self.assertIn("Tarama durduruldu", result)
            provision.assert_not_called()
