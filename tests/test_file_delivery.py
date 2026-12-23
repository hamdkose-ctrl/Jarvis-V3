"""15.5 real temporary folders and reopened report output."""
from pathlib import Path
from tempfile import TemporaryDirectory
from fractions import Fraction
from hashlib import sha256
import json
import unittest

from jarvis.file_changes import (ChangeKind, prepare_relocation,
                                 prepare_restore, observe_after_change, validate_before_change)
from jarvis.file_identity import FileObservationError, observe_folder, select_file
from jarvis.documents.structured_documents import read_documents
from jarvis.documents.document_analysis import group_csv
from jarvis.document_report import prepare_report_output, report_output_matches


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

    def test_report_reopens_exact_total_and_partial_evidence(self):
        first, second = self.root / "a.csv", self.root / "b.csv"
        first.write_bytes(b"team,amount\nA,0.1\n")
        second.write_bytes(b"team,amount\nA,0.2\nB,NaN\n")
        blank, duplicate, bad = (self.root / name for name in
                                 ("header_only.csv", "duplicate.csv", "unreadable.csv"))
        blank.write_bytes(b"team,amount\n")
        duplicate.write_bytes(first.read_bytes())
        bad.write_bytes(b"\xff")
        paths = (first, second, blank, duplicate, bad)
        originals = [path.read_bytes() for path in paths]
        sources = tuple(select_file(path) for path in paths)
        reads = read_documents(sources, byte_budget=sum(map(len, originals)))
        report = group_csv(reads, group_column="team", amount_column="amount",
                           include_identical=False)
        change, payload = prepare_report_output(report, observe_folder(self.root),
                                                "report.json", byte_budget=100000)
        validate_before_change(change, byte_budget=100000, data=payload.data)
        with change.output_path.open("xb") as stream:
            stream.write(payload.data)
        observation = observe_after_change(change, byte_budget=100000)
        self.assertTrue(report_output_matches(observation, payload))
        reopened = json.loads(change.output_path.read_bytes())
        self.assertFalse(reopened["complete"])
        total = reopened["groups"][0]["total"]
        self.assertEqual(Fraction(int(total["numerator"]), int(total["denominator"])),
                         Fraction(3, 10))
        self.assertEqual(reopened["problems"][0]["record"], 3)
        self.assertEqual(reopened["groups"][0]["evidence"][3]["location"],
                         "record:2:column:2")
        self.assertEqual([Path(entry["source"]["path"]).name for entry in reopened["sources"]],
                         [path.name for path in paths])
        self.assertEqual([entry["digest"] for entry in reopened["sources"]],
                         [sha256(raw).hexdigest() for raw in originals[:-1]] + [None])
        self.assertEqual([entry["status"] for entry in reopened["sources"]],
                         ["analyzed", "analyzed", "analyzed", "duplicate_excluded", "read_failed"])
        self.assertEqual(reopened["problems"][1]["reason"], "unreadable_text")
        self.assertEqual([Path(source["path"]).name for source in reopened["duplicates"][0]],
                         [first.name, duplicate.name])
        self.assertEqual([path.read_bytes() for path in paths], originals)
        with self.assertRaisesRegex(FileObservationError, "destination_exists"):
            prepare_report_output(report, observe_folder(self.root), "report.json",
                                  byte_budget=100000)
