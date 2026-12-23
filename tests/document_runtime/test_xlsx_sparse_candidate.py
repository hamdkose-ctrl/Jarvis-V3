"""Real XLSX files, with installed candidate codecs; no Windows acceptance."""
from io import BytesIO
from zipfile import ZipFile
import unittest

from jarvis.documents.structured_documents import StructuredLimits, decode_structured, _worksheet_bounds
from jarvis.file_identity import FileObservationError


class XlsxSparseTests(unittest.TestCase):
    def archive(self, rows):
        result = BytesIO()
        with ZipFile(result, 'w') as output:
            output.writestr('sheet.xml', '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>' + rows + '</sheetData></worksheet>')
        return result.getvalue()

    def test_sparse_grid_rejected_before_dense_materialization(self):
        raw = self.archive('<row r="1"><c r="A1"/></row><row r="1000000"><c r="XFD1000000"/></row>')
        with ZipFile(BytesIO(raw)) as archive:
            with self.assertRaisesRegex(FileObservationError, 'cell_budget_exceeded'):
                _worksheet_bounds(archive, 'sheet.xml', 1000)

    def test_coordinate_inconsistent_or_duplicate_rejected(self):
        for rows in ('<row r="1"><c r="A2"/></row>', '<row r="1"><c r="A1"/><c r="A1"/></row>'):
            with ZipFile(BytesIO(self.archive(rows))) as archive:
                with self.assertRaisesRegex(FileObservationError, 'invalid_xlsx_coordinates'):
                    _worksheet_bounds(archive, 'sheet.xml', 100)

    def test_actual_workbook_coordinates_and_formula(self):
        from openpyxl import Workbook
        raw = BytesIO()
        book = Workbook()
        book.active['B3'] = 42
        book.active['C3'] = '=B3*2'
        book.save(raw)
        book.close()
        values, _ = decode_structured(raw.getvalue(), '.xlsx', StructuredLimits(1000000, 100, 20, 1000, 1))
        self.assertEqual([(v.location, v.text, v.kind) for v in values], [('sheet:1:Sheet:B3', '42', 'number'), ('sheet:1:Sheet:C3:formula', '=B3*2', 'formula')])
        with self.assertRaisesRegex(FileObservationError, 'cell_budget_exceeded'):
            decode_structured(raw.getvalue(), '.xlsx', StructuredLimits(1000000, 100, 8, 1000, 1))
