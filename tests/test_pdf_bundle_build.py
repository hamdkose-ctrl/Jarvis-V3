from pathlib import Path
from subprocess import run
import sys
from tempfile import TemporaryDirectory
import unittest


BUILDER = Path(__file__).resolve().parents[1] / "scripts" / "build_pdf_runtime.py"


class PdfBundleBuildTests(unittest.TestCase):
    def test_unverified_archive_does_not_leave_a_runtime_bundle(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            app = root / "jarvis"
            app.mkdir()
            bad = root / "unverified.tgz"
            bad.write_bytes(b"not an official package")
            result = run([sys.executable, "-B", str(BUILDER), str(bad), str(bad), str(app)],
                         capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("PDFium archive hash mismatch", result.stderr)
            self.assertEqual(tuple(app.iterdir()), ())

    def test_existing_runtime_bundle_is_not_overwritten(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            app = root / "jarvis"
            bundle = app / "pdf-webview-runtime"
            bundle.mkdir(parents=True)
            marker = bundle / "keep.txt"
            marker.write_bytes(b"existing installation")
            result = run([sys.executable, "-B", str(BUILDER), str(root / "absent"),
                          str(root / "absent"), str(app)], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("runtime destination already exists", result.stderr)
            self.assertEqual(marker.read_bytes(), b"existing installation")
