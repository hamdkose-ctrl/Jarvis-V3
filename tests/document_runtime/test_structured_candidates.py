"""Run explicitly in a separately provisioned candidate environment.

No skip-on-missing: the experiment fails if its candidate packages are absent.
"""
from pathlib import Path
from hashlib import sha256
from zipfile import ZipFile
from xml.etree import ElementTree
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook, load_workbook

from jarvis.file_identity import observe_folder, select_file
from jarvis.documents.structured_documents import read_document
from jarvis.documents.structured_documents import StructuredLimits
from jarvis.file_changes import observe_after_change
from jarvis.workbook_conversion import prepare_csv_workbook


class RealDocumentCandidates(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.limits = StructuredLimits(8_000_000, 1000, 10000, 100000, 10)

    def read(self, path):
        selection = select_file(path)
        return read_document(selection, byte_budget=selection.size, structured_limits=self.limits)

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
        raw = ('team,value,notes\r\nA,=1+1,"first\r\nsecond"\r\n'
               'B,0012,\u0130stanbul\r\nC,#DIV/0!,\r\n').encode()
        path.write_bytes(raw)
        doc = read_document(select_file(path), byte_budget=len(raw))
        change, artifact = prepare_csv_workbook(doc, observe_folder(self.root),
            "export.xlsx", output_budget=1000000, limits=self.limits)
        with change.output_path.open("xb") as stream:
            stream.write(artifact.data)
        observe_after_change(change, byte_budget=1000000)
        self.assertEqual(artifact.source_digest, sha256(raw).hexdigest())
        with ZipFile(change.output_path) as package:
            self.assertFalse(any("externalLinks" in name for name in package.namelist()))
            sheet = ElementTree.fromstring(package.read("xl/worksheets/sheet1.xml"))
            self.assertEqual(sheet.findall(".//{*}f"), [])
        book = load_workbook(change.output_path, data_only=False, keep_links=True)
        try:
            cells = [book.active[f"B{row}"] for row in (2, 3, 4)]
            self.assertEqual([cell.value for cell in cells], ["=1+1", "0012", "#DIV/0!"])
            self.assertTrue(all(cell.data_type == "s" for cell in cells))
            self.assertEqual(book.active["C2"].value, "first\r\nsecond")
            self.assertEqual(book.active["C3"].value, "\u0130stanbul")
        finally:
            book.close()
        self.assertEqual(path.read_bytes(), raw)

if __name__ == "__main__":
    unittest.main()
