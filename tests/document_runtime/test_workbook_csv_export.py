"""15.2 developer-only Excel to CSV contract."""
import csv
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jarvis import workbook_conversion
from jarvis.file_identity import FileObservationError, observe_folder, select_file
from jarvis.file_documents import DocumentRead, SourceValue
from jarvis.documents.structured_documents import StructuredLimits


class WorkbookCsvTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.path = self.root / "input.xlsx"
        self.path.write_bytes(b"synthetic observed workbook")
        self.source = select_file(self.path)
        self.folder = observe_folder(self.root)
        self.limits = StructuredLimits(100000, 20, 80, 1000, 5)

    def prepare(self, cells, *, sheet="Energy", budget=1000):
        doc = DocumentRead(self.source, sha256(self.path.read_bytes()).hexdigest(), tuple(cells))
        return workbook_conversion.prepare_workbook_csv(
            doc, self.folder, "output.csv", sheet=sheet, output_budget=budget, limits=self.limits,
        )

    def test_selected_sheet_keeps_positions_literals_and_source(self):
        v = SourceValue
        change, payload = self.prepare((
            v("sheet:1:Energy:A1", "item"), v("sheet:1:Energy:C1", "amount"),
            v("sheet:1:Energy:A2", "0012"), v("sheet:1:Energy:C2", "-2.5", "number"),
            v("sheet:1:Energy:C4", 'note, "quoted"\nsecond line'),
            v("sheet:2:Other:A1", "wrong sheet"),
        ))
        self.assertEqual(list(csv.reader(StringIO(payload.data.decode("utf-8"), newline=""))), [
            ["item", "", "amount"], ["0012", "", "-2.5"], ["", "", ""], ["", "", 'note, "quoted"\nsecond line'],
        ])
        self.assertEqual(change.output_path, self.root / "output.csv")
        self.assertFalse(change.output_path.exists())
        self.assertEqual(self.path.read_bytes(), b"synthetic observed workbook")

    def test_formula_like_text_and_formulas_are_rejected(self):
        v = SourceValue
        for cell in (v("sheet:1:Energy:A2", "  =2+2"), v("sheet:1:Energy:A2", "+2"),
                     v("sheet:1:Energy:A2:formula", "123", "formula")):
            with self.subTest(cell=cell):
                with self.assertRaisesRegex(FileObservationError, "unsafe_csv_cell"):
                    self.prepare((v("sheet:1:Energy:A1", "item"), cell))
        self.assertFalse((self.root / "output.csv").exists())

    def test_missing_sheet_sparse_expansion_and_budget_fail(self):
        v = SourceValue
        cases = (
            ((v("sheet:1:Energy:A1", "item"),), {"sheet": "Missing"}, "sheet_missing_or_ambiguous"),
            ((v("sheet:1:Energy:A1", "item"), v("sheet:1:Energy:Z999", "far")), {}, "workbook_cell_budget_exceeded"),
            ((v("sheet:1:Energy:A1", "item"),), {"budget": 2}, "budget_exceeded"),
        )
        for cells, options, code in cases:
            with self.subTest(code=code):
                with self.assertRaisesRegex(FileObservationError, code):
                    self.prepare(cells, **options)
