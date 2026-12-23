"""Isolated Windows native effect experiment on temporary files only."""
from pathlib import Path
from hashlib import sha256
import json
from tempfile import TemporaryDirectory
import sys
import unittest

from jarvis.file_changes import (ChangeKind, prepare_create,
                                 prepare_relocation, prepare_restore)
from jarvis.file_identity import FileObservationError, observe_folder, select_file
from jarvis.documents.structured_documents import read_document, read_documents
from jarvis.documents.document_analysis import group_csv
from jarvis.document_conversion import prepare_text_export
from jarvis.document_report import (
    CsvReportRead, prepare_report_output, read_csv_report_preview, read_saved_csv_report,
    report_output_matches, save_csv_report, select_csv_report, select_csv_report_destination,
)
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

    def test_native_csv_report_is_reopened_and_keeps_sources_and_colliding_target(self):
        original = (b"team,amount\nA,0.1\n", b"team,amount\nA,0.2\nB,NaN\n")
        paths = (self.source / "alpha.csv", self.source / "beta.csv")
        for path, data in zip(paths, original, strict=True):
            path.write_bytes(data)
        reads = read_documents(tuple(map(select_file, paths)), byte_budget=sum(map(len, original)))
        report = group_csv(reads, group_column="team", amount_column="amount",
                           include_identical=False)
        change, payload = prepare_report_output(report, self.dst_folder, "result.json",
                                                byte_budget=100_000)
        admitted = []

        def admit(actual):
            admitted.append(actual)
            return actual == change

        observed = execute_candidate(change, data=payload.data, byte_budget=100_000, fence=admit)
        self.assertEqual(admitted, [change])
        self.assertTrue(report_output_matches(observed, payload))
        reopened = change.output_path.read_bytes()
        self.assertEqual(sha256(reopened).hexdigest(), payload.digest)
        decoded = json.loads(reopened)
        self.assertFalse(decoded["complete"])
        self.assertEqual(decoded["groups"][0]["total"], {"numerator": "3", "denominator": "10"})
        self.assertEqual(decoded["problems"][0]["record"], 3)
        self.assertEqual(tuple(path.read_bytes() for path in paths), original)

        collision, other = prepare_report_output(report, self.dst_folder, "collision.json",
                                                 byte_budget=100_000)

        def introduce_collision(actual):
            self.assertEqual(actual, collision)
            with collision.output_path.open("xb") as stream:
                stream.write(b"leave intact")
            return True

        with self.assertRaises(EffectUncertain):
            execute_candidate(collision, data=other.data, byte_budget=100_000,
                              fence=introduce_collision)
        self.assertEqual(collision.output_path.read_bytes(), b"leave intact")
        self.assertEqual(change.output_path.read_bytes(), reopened)
        self.assertEqual(tuple(path.read_bytes() for path in paths), original)

    def test_native_csv_text_export_reopens_without_overwriting(self):
        source = self.source / "inventory.csv"
        raw = 'name,amount\n"two\nlines",12\n'.encode("utf-8")
        source.write_bytes(raw)
        doc = read_document(select_file(source), byte_budget=4096)
        change, export = prepare_text_export(doc, self.dst_folder, "report.txt", byte_budget=4096)

        with self.assertRaisesRegex(FileObservationError, "effect_fence_rejected"):
            execute_candidate(change, data=export.data, byte_budget=4096, fence=lambda _: False)
        self.assertFalse(change.output_path.exists())

        def late_collision(actual):
            self.assertEqual(actual, change)
            with change.output_path.open("xb") as stream:
                stream.write(b"existing")
            return True

        with self.assertRaises(EffectUncertain):
            execute_candidate(change, data=export.data, byte_budget=4096, fence=late_collision)
        self.assertEqual(change.output_path.read_bytes(), b"existing")

        fresh, export = prepare_text_export(doc, self.dst_folder, "fresh.txt", byte_budget=4096)
        outcome = execute_candidate(fresh, data=export.data, byte_budget=4096,
                                    fence=lambda actual: actual == fresh)
        reopened = outcome.output.selection.path.read_bytes()
        self.assertEqual(reopened, export.data)
        self.assertEqual(outcome.output.digest, sha256(reopened).hexdigest())
        lines = reopened.decode("utf-8").splitlines()
        self.assertEqual(lines[0], "SOURCE SHA256: " + sha256(raw).hexdigest())
        self.assertIn("text_export_does_not_preserve_layout", lines[1])
        self.assertEqual(json.loads(lines[4]), {"location": "record:2:column:1", "text": "two\nlines"})
        self.assertEqual(source.read_bytes(), raw)

    def test_csv_report_save_rechecks_sources_after_final_admission(self):
        paths = (self.source / "alpha.csv", self.source / "beta.csv")
        for path, amount in zip(paths, (10, 20), strict=True):
            path.write_text(f"team,amount\nA,{amount}\n", encoding="utf-8")
        read = CsvReportRead(select_csv_report(paths, "team", "amount"))
        read_csv_report_preview(read)
        output = self.dest / "report.json"
        binding = select_csv_report_destination(output, read.preview)

        def admit(path):
            self.assertEqual(path, str(output))
            paths[1].write_text("team,amount\nA,109\n", encoding="utf-8")
            return True

        with self.assertRaisesRegex(FileObservationError, "csv_report_sources_changed"):
            save_csv_report(binding, admit=admit)
        self.assertIsNone(binding.observed)
        self.assertFalse(output.exists())


    def test_csv_report_save_rejects_a_replaced_source_until_fresh_preview(self):
        paths = (self.source / "alpha.csv", self.source / "beta.csv")
        inputs = (b"team,amount\nA,0.1\n", b"team,amount\nA,0.2\n")
        for path, data in zip(paths, inputs, strict=True):
            path.write_bytes(data)

        def preview():
            source = select_csv_report(paths, "team", "amount")
            read = CsvReportRead(source)
            read_csv_report_preview(read)
            self.assertIsNotNone(read.preview)
            return read.preview

        destination = self.dest / "report.json"
        stale = select_csv_report_destination(destination, preview())
        backup = self.source / "prior-beta.csv"
        paths[1].rename(backup)
        paths[1].write_bytes(inputs[1])
        self.assertNotEqual(select_file(backup).inode, select_file(paths[1]).inode)
        admitted = []
        with self.assertRaisesRegex(FileObservationError, "csv_report_sources_changed"):
            save_csv_report(stale, admit=admitted.append)
        self.assertEqual(admitted, [])
        self.assertIsNone(stale.observed)
        self.assertFalse(destination.exists())

        fresh = select_csv_report_destination(destination, preview())
        self.assertEqual(save_csv_report(fresh, admit=lambda path: path == str(destination)), str(destination))
        self.assertEqual(read_saved_csv_report(fresh.observed), fresh.preview.text)
        result = json.loads(destination.read_bytes())
        self.assertTrue(result["complete"])
        self.assertEqual(result["groups"][0]["total"], {"numerator": "3", "denominator": "10"})
        self.assertEqual(tuple(path.read_bytes() for path in paths), inputs)
        self.assertEqual(backup.read_bytes(), inputs[1])
