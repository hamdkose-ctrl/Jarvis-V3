"""Run explicitly in a separately provisioned candidate environment.

No skip-on-missing: the experiment fails if its candidate packages are absent.
"""
from pathlib import Path
from hashlib import sha256
from zipfile import ZipFile
from tempfile import TemporaryDirectory
import unittest

from docx import Document
from openpyxl import Workbook, load_workbook
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

from jarvis.file_documents import read_document, select_file
from jarvis.structured_documents import StructuredLimits
from jarvis.docx_replacement import RunReplacement, prepare_docx_replacement
from jarvis.file_changes import observe_folder, observe_after_change
from jarvis.file_documents import FileObservationError
from jarvis.workbook_conversion import prepare_csv_workbook
from jarvis.pdf_raster import raster_pdf_page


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

    def test_docx_preserves_run_style_and_other_parts(self):
        path = self.root / "styled.docx"
        doc = Document()
        paragraph = doc.add_paragraph(style="Title")
        run = paragraph.add_run("Before")
        run.bold = True
        paragraph.add_run(" unchanged")
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "table"
        doc.save(path)
        original = path.read_bytes()
        selection = select_file(path)
        options = dict(expected_digest=sha256(original).hexdigest(), byte_budget=len(original),
                       output_budget=1000000, limits=self.limits)
        folder = observe_folder(self.root)
        change, artifact = prepare_docx_replacement(selection,
            (RunReplacement(1, 1, "Before", "Türkçe"),), folder, "translated.docx", **options)
        with change.output_path.open("xb") as stream:
            stream.write(artifact.data)
        observe_after_change(change, byte_budget=1000000)
        result = Document(change.output_path)
        self.assertEqual(result.paragraphs[0].style.name, "Title")
        self.assertTrue(result.paragraphs[0].runs[0].bold)
        self.assertEqual(result.paragraphs[0].text, "Türkçe unchanged")
        self.assertEqual(result.tables[0].cell(0, 0).text, "table")
        self.assertEqual(path.read_bytes(), original)
        with ZipFile(path) as old, ZipFile(change.output_path) as new:
            self.assertEqual(old.namelist(), new.namelist())
            for name in old.namelist():
                if name != "word/document.xml":
                    self.assertEqual(old.read(name), new.read(name))
        with self.assertRaisesRegex(FileObservationError, "docx_expected_text_mismatch"):
            prepare_docx_replacement(selection, (RunReplacement(1, 1, "wrong", "x"),),
                                     folder, "other.docx", **options)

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

    def test_real_csv_workbook_text_no_formula(self):
        path = self.root / "source.csv"
        raw = 'team,value\nA,=1+1\nB,0012\nC,#DIV/0!\n'.encode()
        path.write_bytes(raw)
        doc = read_document(select_file(path), byte_budget=len(raw))
        change, artifact = prepare_csv_workbook(doc, observe_folder(self.root),
            "export.xlsx", output_budget=1000000, limits=self.limits)
        with change.output_path.open("xb") as stream:
            stream.write(artifact.data)
        observe_after_change(change, byte_budget=1000000)
        book = load_workbook(change.output_path, data_only=False)
        try:
            cells = [book.active[f"B{row}"] for row in (2, 3, 4)]
            self.assertEqual([cell.value for cell in cells], ["=1+1", "0012", "#DIV/0!"])
            self.assertTrue(all(cell.data_type == "s" for cell in cells))
        finally:
            book.close()
        self.assertEqual(path.read_bytes(), raw)

    def test_real_pdf_raster_and_pixel_limit(self):
        path = self.root / "raster.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=144, height=72)
        writer.write(path)
        selected = select_file(path)
        raster = raster_pdf_page(selected, page=1, dpi=144, byte_budget=1000000,
                                 pixel_budget=1000000, png_budget=1000000)
        self.assertEqual((raster.width, raster.height), (288, 144))
        self.assertEqual(raster.source_digest, sha256(path.read_bytes()).hexdigest())
        with self.assertRaisesRegex(FileObservationError, "raster_pixel_budget_exceeded"):
            raster_pdf_page(selected, page=1, dpi=144, byte_budget=1000000,
                            pixel_budget=100, png_budget=1000000)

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
