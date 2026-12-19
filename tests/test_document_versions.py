"""15.3 version and XLSX aggregation contracts, actual CSV/text and typed cells."""
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jarvis.document_analysis import group_xlsx
from jarvis.document_versions import compare_versions, DifferenceKind
from jarvis.file_documents import (DocumentRead, SourceValue, FileObservationError,
                                   read_document, select_file)


class DocumentVersionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def doc(self, name, raw):
        path = self.root / name
        path.write_bytes(raw)
        return read_document(select_file(path), byte_budget=len(raw))

    def test_version_comparison_reports_original_coordinates(self):
        before = self.doc("v1.txt", b"same\nold\nremoved\n")
        after = self.doc("v2.txt", b"same\nnew\n")
        result = compare_versions(before, after)
        self.assertFalse(result.identical_bytes)
        self.assertEqual([(d.location, d.kind) for d in result.differences],
                         [("line:2", DifferenceKind.CHANGED), ("line:3", DifferenceKind.REMOVED)])
        self.assertEqual(result.differences[0].before.value.text, "old")
        self.assertEqual(result.differences[0].after.source.path.name, "v2.txt")
        self.assertIn("coordinate_alignment_not_semantic_conflict", result.limitations)
        self.assertTrue(compare_versions(before, before).identical_bytes)

    def test_duplicate_coordinates_and_inconsistent_digest_rejected(self):
        doc = self.doc("v.txt", b"a\n")
        with self.assertRaisesRegex(FileObservationError, "ambiguous_source_coordinate"):
            compare_versions(doc, replace(doc, values=doc.values * 2))
        with self.assertRaisesRegex(FileObservationError, "inconsistent_observation"):
            compare_versions(doc, replace(doc, values=(SourceValue("line:1", "b"),)))

    def test_xlsx_numeric_cells_only_with_source_locations(self):
        # Typed parser-output fixture, not an actual XLSX codec acceptance.
        path = self.root / "sheet.xlsx"
        path.write_bytes(b"fixture")
        values = tuple(SourceValue("sheet:1:Sales:" + coordinate, text, kind)
                       for coordinate, text, kind in (
                           ("A1", "team", "text"), ("B1", "amount", "text"),
                           ("A2", "A", "text"), ("B2", "0.1", "number"),
                           ("A3", "A", "text"), ("B3", "0.2", "number"),
                           ("A4", "A", "text"), ("B4:formula", "=1+1", "formula"),
                           ("A5", "A", "text"), ("B5", "9", "text"),
                           ("A6", "A", "text")))
        doc = DocumentRead(select_file(path), "fixture-digest", values)
        report = group_xlsx((doc,), sheet_name="Sales", group_column="team",
                            amount_column="amount", include_identical=True)
        self.assertFalse(report.complete)
        self.assertEqual(report.groups[0].total, Fraction(3, 10))
        self.assertEqual([p.record for p in report.problems], [4, 5, 6])
        self.assertEqual(report.groups[0].evidence[-1].value.location, "sheet:1:Sales:B3")
        self.assertEqual(group_xlsx((doc,), sheet_name="Other", group_column="team",
                                   amount_column="amount", include_identical=True).problems[0].reason,
                         "sheet_missing_or_ambiguous")
