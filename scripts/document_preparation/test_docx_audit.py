"""Real DOCX regression fixtures for body coordinates and complex fields."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256
import unittest

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from jarvis.docx_replacement import RunReplacement, prepare_docx_replacement
from jarvis.file_changes import observe_folder
from jarvis.file_documents import FileObservationError, select_file
from jarvis.structured_documents import StructuredLimits


class DocxAuditTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "source.docx"
        self.limits = StructuredLimits(8_000_000, 1000, 10000, 100000, 10)

    def replace(self, edit):
        raw = self.source.read_bytes()
        _, result = prepare_docx_replacement(select_file(self.source), (edit,),
            observe_folder(self.root), "output.docx", expected_digest=sha256(raw).hexdigest(),
            byte_budget=len(raw), output_budget=1000000, limits=self.limits)
        self.assertEqual(self.source.read_bytes(), raw)
        return Document(BytesIO(result.data))

    def test_table_counts_as_body_block_not_paragraph(self):
        doc = Document()
        doc.add_paragraph("same")
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "same"
        doc.add_paragraph("same")
        doc.save(self.source)
        with self.assertRaisesRegex(FileObservationError, "docx_coordinate_missing"):
            self.replace(RunReplacement(2, 1, "same", "wrong"))
        reopened = self.replace(RunReplacement(3, 1, "same", "right"))
        self.assertEqual([p.text for p in reopened.paragraphs], ["same", "right"])
        self.assertEqual(reopened.tables[0].cell(0, 0).text, "same")

    def test_complex_field_result_not_editable_even_across_paragraphs(self):
        doc = Document()
        def marker(paragraph, kind):
            field = OxmlElement("w:fldChar")
            field.set(qn("w:fldCharType"), kind)
            paragraph.add_run()._r.append(field)
        first = doc.add_paragraph()
        marker(first, "begin")
        instruction = OxmlElement("w:instrText")
        instruction.text = " DATE "
        first.add_run()._r.append(instruction)
        marker(first, "separate")
        second = doc.add_paragraph()
        second.add_run("cached")
        marker(second, "end")
        second.add_run("plain").bold = True
        doc.save(self.source)
        with self.assertRaisesRegex(FileObservationError, "complex_docx_run_unsupported"):
            self.replace(RunReplacement(2, 1, "cached", "wrong"))
        reopened = self.replace(RunReplacement(2, 3, "plain", "normal"))
        self.assertEqual(reopened.paragraphs[1].runs[0].text, "cached")
        self.assertEqual(reopened.paragraphs[1].runs[2].text, "normal")
        self.assertTrue(reopened.paragraphs[1].runs[2].bold)
