"""Developer-only checks for the shared structured preview."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jarvis.file_documents import FileObservationError
from jarvis.document_runtime.wasm_preview_session import synthetic_preview


NODE = os.environ.get("JARVIS_FIXTURE_NODE")
ASSETS = os.environ.get("JARVIS_FIXTURE_ASSETS")


class WordWasmTests(unittest.TestCase):
    def preview(self, node, root, **kwargs):
        return synthetic_preview(node, root, pdf_page=2, xlsx_sheet="Sales",
                                 xlsx_range=(3, 2, 3, 2), **kwargs)

    def test_word_is_explicitly_enabled(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            node = root / "node.exe"
            node.touch()
            self.assertFalse(self.preview(node, root).supports("fixture.docx"))
            self.assertTrue(self.preview(node, root, include_docx=True).supports("fixture.docx"))

    @unittest.skipUnless(os.name == "nt" and NODE and ASSETS, "verified Windows fixture assets required")
    def test_real_word_location_and_invalid_inputs(self):
        from docx import Document

        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            target = root / "fixture.docx"
            document = Document()
            document.add_paragraph("T\u00fcrk\u00e7e sat\u0131r")
            document.add_table(rows=2, cols=2).cell(1, 1).text = "De\u011fer"
            document.add_paragraph("Son")
            document.sections[0].header.paragraphs[0].text = "not body content"
            document.save(target)
            raw = target.read_bytes()
            preview = self.preview(NODE, ASSETS, include_docx=True)
            selected = preview.select(target)
            self.assertEqual(selected.read().splitlines(), [
                "body:block:1:paragraph: T\u00fcrk\u00e7e sat\u0131r",
                "body:block:2:row:2:column:2: De\u011fer",
                "body:block:3:paragraph: Son",
            ])
            self.assertEqual(target.read_bytes(), raw)
            malformed = root / "malformed.docx"
            malformed.write_bytes(b"not a Word file")
            with self.assertRaisesRegex(FileObservationError, "invalid_office_package"):
                preview.select(malformed).read()
            replacement = root / "replacement.docx"
            replacement.write_bytes(raw)
            replacement.replace(target)
            with self.assertRaisesRegex(FileObservationError, "selection_changed"):
                selected.read()
            (root / "docx.wasm").write_bytes(b"invalid pinned binary")
            with self.assertRaisesRegex(FileObservationError, "unverified_preview_module"):
                self.preview(NODE, root, include_docx=True).select(target).read()
