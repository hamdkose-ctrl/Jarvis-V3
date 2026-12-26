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
            bundle = app / "pdf-native-runtime"
            bundle.mkdir(parents=True)
            marker = bundle / "keep.txt"
            marker.write_bytes(b"existing installation")
            result = run([sys.executable, "-B", str(BUILDER), str(root / "absent"),
                          str(root / "absent"), str(app)], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("runtime destination already exists", result.stderr)
            self.assertEqual(marker.read_bytes(), b"existing installation")

class OfflinePdfWheelTests(unittest.TestCase):
    def test_runtime_inventory_is_verified_inside_windows_wheel(self):
        from hashlib import sha256
        from runpy import run_path
        from zipfile import ZipFile

        verify = run_path(str(BUILDER.with_name("build_pdf_wheel.py")))["verify_wheel"]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = root / "pdf-native-runtime"
            runtime.mkdir()
            (runtime / "payload.bin").write_bytes(b"verified bytes")
            (runtime / "vendor.dist-info").mkdir()
            (runtime / "vendor.dist-info" / "WHEEL").write_bytes(b"vendor metadata")
            wheel = root / "jarvis_v3-0.1.0-py3-none-win_amd64.whl"
            metadata = "jarvis_v3-0.1.0.dist-info/WHEEL"
            entry = "jarvis/pdf-native-runtime/payload.bin"
            with ZipFile(wheel, "w") as archive:
                archive.writestr(metadata, "Wheel-Version: 1.0\nTag: py3-none-win_amd64\n")
                archive.writestr(entry, b"verified bytes")
                archive.writestr("jarvis/pdf-native-runtime/vendor.dist-info/WHEEL", b"vendor metadata")
            self.assertEqual(verify(wheel, runtime), sha256(wheel.read_bytes()).hexdigest())

            for contents in ({}, {entry: b"changed"}, {entry: b"verified bytes", entry + ".extra": b"extra"}):
                with self.subTest(contents=contents), ZipFile(wheel, "w") as archive:
                    archive.writestr(metadata, "Wheel-Version: 1.0\nTag: py3-none-win_amd64\n")
                    archive.writestr("jarvis/pdf-native-runtime/vendor.dist-info/WHEEL", b"vendor metadata")
                    for name, data in contents.items():
                        archive.writestr(name, data)
                with self.assertRaisesRegex(ValueError, "runtime"):
                    verify(wheel, runtime)

    def test_universal_wheel_is_not_accepted_as_windows_package(self):
        from runpy import run_path
        from zipfile import ZipFile

        verify = run_path(str(BUILDER.with_name("build_pdf_wheel.py")))["verify_wheel"]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            wheel = root / "jarvis_v3-0.1.0-py3-none-any.whl"
            with ZipFile(wheel, "w") as archive:
                archive.writestr("jarvis_v3-0.1.0.dist-info/WHEEL", "Tag: py3-none-any\n")
            with self.assertRaisesRegex(ValueError, "Windows x64"):
                verify(wheel, root)
