"""The offline OCR package can be unpacked only from pinned assets."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

from jarvis.file_documents import FileObservationError
from jarvis.document_runtime.sandbox_ocr_package import prepare_fixture_ocr


class SandboxOcrPackageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.assets = Path(tmp.name)
        self.archive = self.assets / "ocr-fixture.zip"
        self.manifest = self.assets / "ocr-fixture-manifest.json"
        self.files = {"engine/tesseract-core-lstm.wasm.js": b"offline engine", "licenses/tesseract-core.txt": b"license",
                      "lang/tur.traineddata": b"tur", "lang/eng.traineddata": b"eng"}

    def write_bundle(self, files=None, metadata=None):
        files = self.files if files is None else files
        with ZipFile(self.archive, "x", ZIP_DEFLATED) as archive:
            for n, data in files.items():
                archive.writestr(n, data)
        rows = {n: [len(data), sha256(data).hexdigest()] for n, data in files.items()}
        if metadata:
            rows.update(metadata)
        self.manifest.write_text(json.dumps({"sha256": sha256(self.archive.read_bytes()).hexdigest(),
                                             "files": rows}), encoding="ascii")

    def test_verified_package_prepared_and_reused_without_unpacking_again(self):
        self.write_bundle()
        ready = prepare_fixture_ocr(self.assets)
        for n, data in self.files.items():
            self.assertEqual((ready / n).read_bytes(), data)
        before = (ready / "engine/tesseract-core-lstm.wasm.js").stat().st_mtime_ns
        self.assertEqual(prepare_fixture_ocr(self.assets), ready)
        self.assertEqual((ready / "engine/tesseract-core-lstm.wasm.js").stat().st_mtime_ns, before)

    def test_corrupt_archive_never_becomes_ready(self):
        self.write_bundle()
        with self.archive.open("ab") as f:
            f.write(b"unexpected bytes")
        with self.assertRaises(FileObservationError):
            prepare_fixture_ocr(self.assets)
        self.assertFalse((self.assets / "ocr").exists())

    def test_traversal_names_refused_even_if_manifest_lists_them(self):
        self.write_bundle({**self.files, "../outside.txt": b"not accepted"})
        with self.assertRaises(FileObservationError):
            prepare_fixture_ocr(self.assets)
        self.assertFalse((self.assets / "ocr").exists())

    def test_per_file_digest_failure_never_publishes_partial_extraction(self):
        self.write_bundle(metadata={"engine/tesseract-core-lstm.wasm.js": [len(self.files["engine/tesseract-core-lstm.wasm.js"]), "0" * 64]})
        with self.assertRaises(FileObservationError):
            prepare_fixture_ocr(self.assets)
        self.assertFalse((self.assets / "ocr").exists())


    def test_native_binary_cannot_be_added_to_wasm_package(self):
        self.write_bundle({**self.files, "bin/tesseract.exe": b"obsolete"})
        with self.assertRaises(FileObservationError):
            prepare_fixture_ocr(self.assets)
        self.assertFalse((self.assets / "ocr").exists())