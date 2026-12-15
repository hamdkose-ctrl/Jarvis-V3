"""Isolated Windows native effect experiment on temporary files only."""
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest

from jarvis.file_changes import (ChangeKind, observe_folder, prepare_create,
                                 prepare_relocation, prepare_restore)
from jarvis.file_documents import FileObservationError, select_file
from jarvis.windows_file_effects import execute_candidate, EffectUncertain


@unittest.skipUnless(sys.platform == "win32", "real Windows file effect")
class WindowsFileEffectTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.source, self.dest = root / "source", root / "dest"
        self.source.mkdir()
        self.dest.mkdir()
        self.src_folder = observe_folder(self.source)
        self.dst_folder = observe_folder(self.dest)

    def test_native_create_move_and_restore(self):
        data = "Türkçe".encode()
        create = prepare_create(self.src_folder, "a.txt", data, byte_budget=100)
        observed = execute_candidate(create, data=data, byte_budget=100, fence=lambda _: True)
        self.assertEqual(observed.output.selection.path.read_bytes(), data)
        move = prepare_relocation(observed.output.selection, self.dst_folder, "b.txt",
                                  kind=ChangeKind.MOVE, byte_budget=100)
        moved = execute_candidate(move, byte_budget=100, fence=lambda _: True)
        self.assertFalse(create.output_path.exists())
        self.assertEqual(moved.output.selection.inode, observed.output.selection.inode)
        restore = prepare_restore(moved, self.src_folder, byte_budget=100)
        restored = execute_candidate(restore, byte_budget=100, fence=lambda _: True)
        self.assertEqual(restored.output.selection.path.read_bytes(), data)
        self.assertFalse(move.output_path.exists())

    def test_native_fence_and_late_collision_do_not_overwrite(self):
        path = self.source / "a.txt"
        path.write_bytes(b"original")
        move = prepare_relocation(select_file(path), self.dst_folder, "b.txt",
                                  kind=ChangeKind.MOVE, byte_budget=100)
        with self.assertRaisesRegex(FileObservationError, "effect_fence_rejected"):
            execute_candidate(move, byte_budget=100, fence=lambda _: False)
        self.assertFalse(move.output_path.exists())
        self.assertEqual(path.read_bytes(), b"original")

        def collision(_):
            move.output_path.write_bytes(b"keep")
            return True

        with self.assertRaises(EffectUncertain):
            execute_candidate(move, byte_budget=100, fence=collision)
        self.assertEqual(move.output_path.read_bytes(), b"keep")
        self.assertEqual(path.read_bytes(), b"original")
