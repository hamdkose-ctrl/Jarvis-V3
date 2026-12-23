"""Isolated Windows native effect experiment on temporary files only."""
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest

from jarvis.file_changes import (ChangeKind, prepare_create,
                                 prepare_relocation, prepare_restore)
from jarvis.file_identity import FileObservationError, observe_folder, select_file
from jarvis.windows.windows_file_effects import execute_candidate, EffectUncertain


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

    def test_native_same_folder_rename_keeps_file_identity(self):
        path = self.source / "before.txt"
        path.write_bytes(b"same bytes")
        selected = select_file(path)
        rename = prepare_relocation(selected, self.src_folder, "çalışma.txt",
                                    kind=ChangeKind.RENAME, byte_budget=100)
        renamed = execute_candidate(rename, byte_budget=100, fence=lambda _: True)
        self.assertFalse(path.exists())
        self.assertEqual(renamed.output.selection.inode, selected.inode)
        self.assertEqual(renamed.output.selection.path.read_bytes(), b"same bytes")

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

    def test_same_name_replacement_rejected_before_native_effect(self):
        path = self.source / "source.txt"
        path.write_bytes(b"same payload")
        selected = select_file(path)
        move = prepare_relocation(selected, self.dst_folder, "destination.txt",
                                  kind=ChangeKind.MOVE, byte_budget=100)
        old = path.with_name("old.txt")
        path.rename(old)
        path.write_bytes(b"same payload")
        self.assertNotEqual(select_file(path).inode, selected.inode)
        approvals = []
        with self.assertRaisesRegex(FileObservationError, "selection_changed"):
            execute_candidate(move, byte_budget=100, fence=lambda effect: approvals.append(effect))
        self.assertEqual(approvals, [])
        self.assertEqual(path.read_bytes(), b"same payload")
        self.assertEqual(old.read_bytes(), b"same payload")
        self.assertFalse(move.output_path.exists())

    def test_quarantine_restore_never_overwrites_recreated_original(self):
        path = self.source / "original.txt"
        path.write_bytes(b"original")
        selected = select_file(path)
        hold = prepare_relocation(selected, self.dst_folder, "held.txt",
                                  kind=ChangeKind.QUARANTINE, byte_budget=100)
        held = execute_candidate(hold, byte_budget=100, fence=lambda _: True)
        self.assertFalse(path.exists())
        self.assertEqual(held.output.selection.inode, selected.inode)
        restore = prepare_restore(held, self.src_folder, byte_budget=100)

        def late_collision(_):
            with path.open("xb") as stream:
                stream.write(b"other")
            return True

        with self.assertRaises(EffectUncertain):
            execute_candidate(restore, byte_budget=100, fence=late_collision)
        self.assertEqual(path.read_bytes(), b"other")
        self.assertEqual(hold.output_path.read_bytes(), b"original")
        with self.assertRaisesRegex(FileObservationError, "destination_exists"):
            prepare_restore(held, self.src_folder, byte_budget=100)
        path.rename(path.with_name("other.txt"))
        fresh = prepare_restore(held, self.src_folder, byte_budget=100)
        restored = execute_candidate(fresh, byte_budget=100, fence=lambda _: True)
        self.assertEqual(restored.output.selection.inode, selected.inode)
        self.assertEqual(path.read_bytes(), b"original")
        self.assertEqual(path.with_name("other.txt").read_bytes(), b"other")
        self.assertFalse(hold.output_path.exists())
