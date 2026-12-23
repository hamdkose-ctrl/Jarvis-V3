from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from jarvis.document_runtime.codec_protocol import digest
import prepare_document_bundle as bundle


class WordBundleTests(TestCase):
    def test_exact_word_reader_and_notices_are_installed_together(self):
        module = b"fixed-test-word-module"
        source = BytesIO()
        with ZipFile(source, "w") as archive:
            archive.writestr("docx.wasm", module)
            archive.writestr("manifest.json", "{}")
            archive.writestr("notices/example/MIT", "test notice")
        payload = source.getvalue()
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "assets").mkdir()
            archive = root / "word.zip"
            archive.write_bytes(payload)
            with patch.object(bundle, "DOCX_WASM_SHA256", digest(module), create=True):
                with self.assertRaisesRegex(ValueError, "component_digest_mismatch"):
                    bundle._stage_word_archive(archive, root, digest(b"wrong"))
                bundle._stage_word_archive(archive, root, digest(payload))
            self.assertEqual((root / "assets" / "docx.wasm").read_bytes(), module)
            self.assertEqual((root / "licenses/docx-source/notices/example/MIT").read_text(), "test notice")
