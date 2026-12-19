from pathlib import Path
import unittest

from probe_ocr import tesseract_arguments


class OcrProbeContractTests(unittest.TestCase):
    def test_tsv_does_not_require_named_config_in_language_directory(self):
        args = tesseract_arguments(Path("fixture.png"), "stdout", Path("language"))
        self.assertEqual(args, ("fixture.png", "stdout", "--tessdata-dir", "language",
                                "-l", "tur+eng", "--psm", "6", "-c", "tessedit_create_tsv=1"))
