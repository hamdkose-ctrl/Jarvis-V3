from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from jarvis.file_documents import DocumentIsolationUnavailable, SourceValue
from sandbox_preview_bridge import fixture_preview


class SelectedBackendTests(TestCase):
    def setUp(self):
        self.sandbox = Mock()
        self.light = Mock()
        self.reader = fixture_preview(lambda path: 1 if path.suffix == ".pdf" else "Energy!A2",
                                      self.sandbox, selected_decode=self.light)
        self.scratch = self.enterContext(TemporaryDirectory())
        self.root = Path(self.scratch).resolve()

    def test_selected_read_reuses_source_and_target_without_dispatching_to_sandbox(self):
        for suffix, location, coords in (
            (".pdf", "page:1", {"page": 1}),
            (".docx", "body:block:1:paragraph", {}),
            (".xlsx", "Energy!A2", {"sheet": "Energy", "range": (2, 1, 2, 1)}),
        ):
            with self.subTest(suffix=suffix):
                path = self.root / ("fixture" + suffix)
                path.write_bytes(b"known fixture")
                self.light.return_value = (SourceValue(location, "0012"),)
                self.assertEqual(self.reader.select(path).read(), location + ": 0012")
                self.light.assert_called_with(suffix, b"known fixture", coords, location if coords else None)
        self.sandbox.assert_not_called()

    def test_rejected_lightweight_read_does_not_retry_document_in_sandbox(self):
        path = self.root / "fixture.pdf"
        path.write_bytes(b"known fixture")
        self.light.side_effect = DocumentIsolationUnavailable("isolation_unavailable")
        with self.assertRaisesRegex(DocumentIsolationUnavailable, "isolation_unavailable"):
            self.reader.select(path).read()
        self.sandbox.assert_not_called()

    def test_pdf_table_conversion_keeps_existing_sandbox_backend(self):
        self.sandbox.return_value = ("fake output",)
        self.assertEqual(self.reader.pdf_table(b"fixture", 1, 2), ("fake output",))
        self.sandbox.assert_called_once_with(".pdf", b"fixture", {"pdf_table": [1, 2]}, None)
        self.light.assert_not_called()
