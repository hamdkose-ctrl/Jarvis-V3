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


if __name__ == "__main__":
    unittest.main()
