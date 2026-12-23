"""Dependency-free boundary tests, not actual renderer/Excel acceptance."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jarvis.file_documents import select_file, FileObservationError
from jarvis.structured_documents import read_document
from jarvis.file_changes import observe_folder
from jarvis.pdf_raster import PageRaster, bind_page_ocr
from jarvis.workbook_conversion import prepare_csv_workbook
from jarvis.structured_documents import StructuredLimits


class RasterWorkbookBoundaryTests(unittest.TestCase):
    def test_wrong_raster_identity_and_invalid_format_rejected(self):
        with TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "scan.pdf"
            path.write_bytes(b"fixture")
            selection = select_file(path)
            raster = PageRaster(selection, "source", 1, 100, 100, b"fixture")
            with self.assertRaisesRegex(FileObservationError, "ocr_raster_identity_mismatch"):
                bind_page_ocr(raster, b"", observed_raster_digest="wrong",
                              byte_budget=100, word_budget=10)
            with self.assertRaisesRegex(FileObservationError, "invalid_ocr_raster"):
                bind_page_ocr(raster, b"", observed_raster_digest=raster.digest,
                              byte_budget=100, word_budget=10)
            with self.assertRaisesRegex(FileObservationError, "unsupported_format"):
                read_document(selection, byte_budget=100,
                              structured_limits=StructuredLimits(100000, 100, 10, 100, 1))


    def test_workbook_budget_and_text_limits_before_engine(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            path = root / "data.csv"
            path.write_bytes(b"a,b\n1,2\n")
            doc = read_document(select_file(path), byte_budget=100)
            with self.assertRaisesRegex(FileObservationError, "workbook_cell_budget_exceeded"):
                prepare_csv_workbook(doc, observe_folder(root), "out.xlsx", output_budget=10000,
                                     limits=StructuredLimits(100000, 100, 3, 100, 1))
            path.write_bytes(b"a\x01\n")
            doc = read_document(select_file(path), byte_budget=100)
            with self.assertRaisesRegex(FileObservationError, "unrepresentable_workbook_text"):
                prepare_csv_workbook(doc, observe_folder(root), "out.xlsx", output_budget=10000,
                                     limits=StructuredLimits(100000, 100, 10, 100, 1))
            self.assertFalse((root / "out.xlsx").exists())
