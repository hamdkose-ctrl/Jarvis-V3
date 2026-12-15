"""Run explicitly in a separately provisioned candidate environment.

No skip-on-missing: the experiment fails if its candidate packages are absent.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from docx import Document
from openpyxl import Workbook
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

from jarvis.file_documents import read_document, select_file
from jarvis.structured_documents import StructuredLimits


class RealDocumentCandidates(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.limits = StructuredLimits(8_000_000, 1000, 10000, 100000, 10)

    def read(self, path):
        selection = select_file(path)
        return read_document(selection, byte_budget=selection.size, structured_limits=self.limits)

    def test_docx_body_and_table(self):
        path = self.root / "word.docx"
        doc = Document()
        doc.add_paragraph("Türkçe kaynak")
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "Değer"
        doc.save(path)
        result = self.read(path)
        self.assertEqual([(v.location, v.text) for v in result.values], [
            ("body:block:1:paragraph", "Türkçe kaynak"),
            ("body:block:2:row:1:column:1", "Değer")])
        self.assertTrue(result.limitations)

    def test_xlsx_sheet_cell_formula(self):
        path = self.root / "table.xlsx"
        book = Workbook()
        sheet = book.active
        sheet.title = "Satış"
        sheet["B3"] = 42
        sheet["C3"] = "=B3*2"
        book.save(path)
        book.close()
        result = self.read(path)
        self.assertEqual([(v.location, v.text) for v in result.values], [
            ("sheet:1:Satış:B3", "42"), ("sheet:1:Satış:C3:formula", "=B3*2")])
        self.assertTrue(result.limitations)

    def test_pdf_text_page_and_blank_page(self):
        path = self.root / "pages.pdf"
        writer = PdfWriter()
        page = writer.add_blank_page(width=300, height=300)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 20 100 Td (Source 42) Tj ET")
        page[NameObject("/Contents")] = writer._add_object(stream)
        writer.add_blank_page(width=300, height=300)
        writer.write(path)
        result = self.read(path)
        self.assertEqual(result.values[0].location, "page:1")
        self.assertIn("Source 42", result.values[0].text)
        self.assertIn("page:2:no_extracted_text_ocr_or_blank", result.limitations)


if __name__ == "__main__":
    unittest.main()
