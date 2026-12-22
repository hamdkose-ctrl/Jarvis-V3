import unittest


class OcrRasterResolutionTests(unittest.TestCase):
    def test_a4_uses_highest_fitting_dpi(self):
        from legacy_document_codecs import _raster_scale

        self.assertEqual(_raster_scale(595.28, 841.89, 144, 2_000_000, fit_for_ocr=True), 143 / 72)

    def test_small_page_keeps_requested_dpi(self):
        from legacy_document_codecs import _raster_scale

        self.assertEqual(_raster_scale(144, 72, 144, 2_000_000, fit_for_ocr=True), 2)

    def test_explicit_export_does_not_lower_resolution(self):
        from jarvis.file_documents import FileObservationError
        from legacy_document_codecs import _raster_scale

        with self.assertRaisesRegex(FileObservationError, "raster_pixel_budget_exceeded"):
            _raster_scale(595.28, 841.89, 144, 2_000_000, fit_for_ocr=False)

    def test_ocr_refuses_page_below_minimum_resolution(self):
        from jarvis.file_documents import FileObservationError
        from legacy_document_codecs import _raster_scale

        with self.assertRaisesRegex(FileObservationError, "raster_pixel_budget_exceeded"):
            _raster_scale(2000, 3000, 144, 2_000_000, fit_for_ocr=True)
