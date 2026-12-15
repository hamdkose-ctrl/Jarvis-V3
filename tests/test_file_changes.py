"""Real temporary files verify intent and output; no Core acceptance claimed."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jarvis.file_changes import (ChangeKind, observe_folder, prepare_create,
                                 prepare_relocation, prepare_restore,
                                 validate_before_change, observe_after_change,
                                 content_identity, ChangeObservation)
from jarvis.file_documents import FileObservationError, select_file


class FileChangeTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.src = self.root / "source"
        self.dst = self.root / "destination"
        self.src.mkdir()
        self.dst.mkdir()
        self.from_folder = observe_folder(self.src)
        self.to_folder = observe_folder(self.dst)

    def make(self, name="a.txt", data=b"source"):
        p = self.src / name
        p.write_bytes(data)
        return p

    def test_create_payload_and_reopened_output(self):
        data = "Türkçe rapor".encode()
        change = prepare_create(self.to_folder, "rapor.txt", data, byte_budget=100)
        with self.assertRaisesRegex(FileObservationError, "create_payload_changed"):
            validate_before_change(change, byte_budget=100, data=b"other")
        validate_before_change(change, byte_budget=100, data=data)
        with change.output_path.open("xb") as stream:
            stream.write(data)
        evidence = observe_after_change(change, byte_budget=100)
        self.assertEqual(evidence.output.selection.size, len(data))
        self.assertEqual(change.output_path.read_bytes(), data)
        with self.assertRaisesRegex(FileObservationError, "destination_exists"):
            validate_before_change(change, byte_budget=100, data=data)

    def test_same_volume_move_and_restore_real_identity(self):
        p = self.make()
        change = prepare_relocation(select_file(p), self.to_folder, "b.txt",
                                    kind=ChangeKind.MOVE, byte_budget=100)
        validate_before_change(change, byte_budget=100)
        p.rename(change.output_path)  # controlled empty test fixture only
        evidence = observe_after_change(change, byte_budget=100)
        self.assertFalse(p.exists())
        self.assertEqual(evidence.output.selection.inode, change.source.selection.inode)
        restore = prepare_restore(evidence, self.from_folder, byte_budget=100)
        validate_before_change(restore, byte_budget=100)
        change.output_path.rename(restore.output_path)
        recovered = observe_after_change(restore, byte_budget=100)
        self.assertEqual(recovered.output.selection.path, p)
        self.assertEqual(p.read_bytes(), b"source")

    def test_collisions_and_unsafe_names_never_change_files(self):
        p = self.make()
        occupied = self.dst / "A.txt"
        occupied.write_bytes(b"keep")
        for name, reason in (("a.txt", "destination_exists"), ("../x", "invalid_destination_name"),
                             ("NUL.txt", "invalid_destination_name"), ("a:stream", "invalid_destination_name"),
                             ("a. ", "invalid_destination_name"), ("COM¹.txt", "invalid_destination_name")):
            with self.subTest(name=name):
                with self.assertRaisesRegex(FileObservationError, reason):
                    prepare_relocation(select_file(p), self.to_folder, name,
                                       kind=ChangeKind.MOVE, byte_budget=100)
        self.assertEqual(p.read_bytes(), b"source")
        self.assertEqual(occupied.read_bytes(), b"keep")

    def test_changed_source_and_false_copy_are_rejected(self):
        p = self.make()
        change = prepare_relocation(select_file(p), self.to_folder, "b.txt",
                                    kind=ChangeKind.QUARANTINE, byte_budget=100)
        change.output_path.write_bytes(p.read_bytes())
        with self.assertRaisesRegex(FileObservationError, "output_identity_mismatch"):
            observe_after_change(change, byte_budget=100)
        change.output_path.unlink()
        p.rename(self.src / "old.txt")
        p.write_bytes(b"source")
        with self.assertRaisesRegex(FileObservationError, "selection_changed"):
            validate_before_change(change, byte_budget=100)

    def test_restore_collision_and_changed_output(self):
        p = self.make()
        change = prepare_relocation(select_file(p), self.to_folder, "held.txt",
                                    kind=ChangeKind.QUARANTINE, byte_budget=100)
        p.rename(change.output_path)
        evidence = observe_after_change(change, byte_budget=100)
        p.write_bytes(b"new file")
        with self.assertRaisesRegex(FileObservationError, "destination_exists"):
            prepare_restore(evidence, self.from_folder, byte_budget=100)
        self.assertEqual(p.read_bytes(), b"new file")
        p.unlink()
        change.output_path.write_bytes(b"different")
        with self.assertRaises(FileObservationError):
            prepare_restore(evidence, self.from_folder, byte_budget=100)

    def test_forged_change_kind_and_cross_folder_rename_rejected(self):
        p = self.make()
        move = prepare_relocation(select_file(p), self.to_folder, "b.txt",
                                  kind=ChangeKind.MOVE, byte_budget=100)
        for change, reason in ((replace(move, kind="move"), "invalid_typed_change"),
                               (replace(move, kind=ChangeKind.RENAME), "rename_requires_same_folder")):
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(FileObservationError, reason):
                    validate_before_change(change, byte_budget=100)
                with self.assertRaisesRegex(FileObservationError, reason):
                    observe_after_change(change, byte_budget=100)
        self.assertEqual(p.read_bytes(), b"source")
        self.assertFalse(move.output_path.exists())

    def test_restore_rejects_unrelated_output_even_with_matching_bytes(self):
        p = self.make()
        move = prepare_relocation(select_file(p), self.to_folder, "b.txt",
                                  kind=ChangeKind.MOVE, byte_budget=100)
        p.rename(move.output_path)
        unrelated = self.dst / "unrelated.txt"
        unrelated.write_bytes(b"source")
        forged = ChangeObservation(move, content_identity(select_file(unrelated), byte_budget=100))
        with self.assertRaisesRegex(FileObservationError, "restore_source_changed"):
            prepare_restore(forged, self.from_folder, byte_budget=100)
        self.assertFalse(p.exists())
        self.assertEqual(unrelated.read_bytes(), b"source")
        self.assertEqual(move.output_path.read_bytes(), b"source")
