import importlib
from hashlib import sha256
from json import dumps
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest


class PdfRuntimeTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.find_spec("jarvis.pdf_runtime")
        self.assertIsNotNone(spec, "no verified PDF runtime entry point")
        self.runtime = importlib.import_module("jarvis.pdf_runtime")

    def test_runtime_is_unavailable_without_an_exact_verified_bundle(self):
        with TemporaryDirectory() as root:
            path = Path(root)
            with self.assertRaises(self.runtime.PdfRuntimeUnavailable):
                self.runtime.verified_executable(path)
            files = {name: name.encode() for name in self.runtime.RUNTIME_FILES}
            for name, contents in files.items():
                (path / name).parent.mkdir(parents=True, exist_ok=True)
                (path / name).write_bytes(contents)
            (path / "hashes.json").write_text(dumps({
                name: sha256(contents).hexdigest() for name, contents in files.items()}))
            self.assertEqual(self.runtime.verified_executable(path), path / "python.exe")
            (path / "pypdfium2_raw/pdfium.dll").write_bytes(b"changed")
            with self.assertRaises(self.runtime.PdfRuntimeUnavailable):
                self.runtime.verified_executable(path)

    def test_unknown_capacity_fails_and_input_tracks_live_capacity(self):
        with self.assertRaises(self.runtime.PdfRuntimeUnavailable):
            self.runtime.budget_for(None)
        with self.assertRaises(self.runtime.PdfRuntimeUnavailable):
            self.runtime.budget_for(250 << 20)
        small = self.runtime.budget_for(2 << 30)
        large = self.runtime.budget_for(4 << 30)
        self.assertGreater(large.input_bytes, small.input_bytes)
        self.assertGreater(small.output_bytes, 0)

    def test_precancel_prevents_looking_for_runtime_or_input(self):
        stop = Event()
        stop.set()
        with self.assertRaisesRegex(OSError, "cancelled"):
            self.runtime.run_pdf(None, None, None, expected=None, budget=None, stop=stop)
