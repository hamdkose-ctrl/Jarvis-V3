from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from jarvis.document_runtime import wasm_preview_session as preview
from jarvis.file_documents import FileObservationError


class PreviewRuntimeTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.group = self.root / "guest"
        (self.group / "bin").mkdir(parents=True)
        (self.group / "assets").mkdir()
        self.node = self.group / "bin" / "node.exe"
        self.node.write_bytes(b"synthetic executable")
        self.target = self.root / "snapshot"
        self.target.mkdir()
        self.enterContext(patch.object(preview, "NODE_SHA256", sha256(self.node.read_bytes()).hexdigest()))
        self.modules = self.enterContext(patch.object(preview, "_verified_module",
                                                     side_effect=lambda _, kind: kind.encode("ascii")))
        self.enterContext(patch.object(preview, "_verified_reader_bundle", return_value=b"fixed bundle"))

    def test_snapshot_includes_only_verified_reader_files(self):
        (self.group / "assets" / "not-a-reader.txt").write_bytes(b"unrelated")
        preview.stage_selected_preview_runtime(self.group, self.target)
        self.assertEqual({p.relative_to(self.target).as_posix() for p in self.target.rglob("*") if p.is_file()},
                         {"node.exe", "pdf.wasm", "docx.wasm", "xlsx.wasm", "reader.bundle.cjs"})
        self.assertEqual((self.target / "node.exe").read_bytes(), b"synthetic executable")

    def test_wrong_node_is_not_published_or_run(self):
        self.node.write_bytes(b"changed executable")
        with self.assertRaisesRegex(FileObservationError, "unverified_preview_node"):
            preview.stage_selected_preview_runtime(self.group, self.target)
        self.assertEqual(tuple(self.target.iterdir()), ())

    def test_wrong_reader_module_is_not_published(self):
        self.modules.side_effect = FileObservationError("unverified_preview_module")
        with self.assertRaisesRegex(FileObservationError, "unverified_preview_module"):
            preview.stage_selected_preview_runtime(self.group, self.target)
        self.assertEqual(tuple(self.target.iterdir()), ())
