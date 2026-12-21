"""Dependency-free boundary tests, not actual renderer/Excel acceptance."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jarvis.file_documents import select_file, read_document, FileObservationError
from jarvis.file_changes import observe_folder
from jarvis.pdf_raster import PageRaster, bind_page_ocr, raster_pdf_page
from jarvis.workbook_conversion import prepare_csv_workbook
from jarvis.structured_documents import StructuredLimits


class RasterWorkbookBoundaryTests(unittest.TestCase):
    def test_wrong_raster_identity_and_invalid_page_rejected(self):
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
            with self.assertRaisesRegex(FileObservationError, "invalid_pdf_raster_request"):
                raster_pdf_page(selection, page=0, dpi=150, byte_budget=100,
                                pixel_budget=10000, png_budget=10000)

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


class OcrRasterResolutionTests(unittest.TestCase):
    def test_a4_uses_highest_fitting_dpi(self):
        from jarvis.pdf_raster import _raster_scale

        self.assertEqual(_raster_scale(595.28, 841.89, 144, 2_000_000, fit_for_ocr=True), 143 / 72)

    def test_small_page_keeps_requested_dpi(self):
        from jarvis.pdf_raster import _raster_scale

        self.assertEqual(_raster_scale(144, 72, 144, 2_000_000, fit_for_ocr=True), 2)

    def test_explicit_export_does_not_lower_resolution(self):
        from jarvis.file_documents import FileObservationError
        from jarvis.pdf_raster import _raster_scale

        with self.assertRaisesRegex(FileObservationError, "raster_pixel_budget_exceeded"):
            _raster_scale(595.28, 841.89, 144, 2_000_000, fit_for_ocr=False)

    def test_ocr_refuses_page_below_minimum_resolution(self):
        from jarvis.file_documents import FileObservationError
        from jarvis.pdf_raster import _raster_scale

        with self.assertRaisesRegex(FileObservationError, "raster_pixel_budget_exceeded"):
            _raster_scale(2000, 3000, 144, 2_000_000, fit_for_ocr=True)
