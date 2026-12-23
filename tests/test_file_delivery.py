"""15.5 real temporary folders and reopened report output."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jarvis.file_changes import (ChangeKind, prepare_relocation,
                                 prepare_restore, observe_after_change)
from jarvis.file_identity import FileObservationError, observe_folder, select_file


class FileDeliveryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_replaced_folder_not_same_restore_target(self):
        source_dir, dest_dir = self.root / "src", self.root / "dst"
        source_dir.mkdir()
        dest_dir.mkdir()
        path = source_dir / "a.txt"
        path.write_bytes(b"source")
        change = prepare_relocation(select_file(path), observe_folder(dest_dir), "b.txt",
                                    kind=ChangeKind.MOVE, byte_budget=100)
        path.rename(change.output_path)
        evidence = observe_after_change(change, byte_budget=100)
        source_dir.rename(self.root / "old")
        source_dir.mkdir()
        with self.assertRaisesRegex(FileObservationError, "original_folder_mismatch"):
            prepare_restore(evidence, observe_folder(source_dir), byte_budget=100)
        self.assertEqual(change.output_path.read_bytes(), b"source")
