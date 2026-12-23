"""15.3 real CSV inputs: source-aware exact calculations and partial failures."""
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jarvis.documents.document_analysis import group_csv, literal_matches
from jarvis.file_identity import select_file
from jarvis.documents.structured_documents import read_documents
from jarvis.document_report import CsvOperation, CsvReportRead, read_csv_report_preview, select_csv_report


class DocumentAnalysisTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def read(self, inputs):
        selections = []
        for name, data in inputs:
            path = self.root / name
            path.write_bytes(data)
            selections.append(select_file(path))
        return read_documents(selections, byte_budget=sum(s.size for s in selections))

    def test_exact_multi_file_group_totals_and_sources(self):
        reads = self.read((("first.csv", b"team,amount\nA,0.1\nB,2\n"),
                           ("second.csv", b"amount,team\n0.2,A\n-1,B\n")))
        report = group_csv(reads, group_column="team", amount_column="amount",
                           include_identical=True)
        self.assertTrue(report.complete)
        self.assertEqual([(g.group, g.total, g.count) for g in report.groups],
                         [("A", Fraction(3, 10), 2), ("B", Fraction(1), 2)])
        evidence = report.groups[0].evidence
        self.assertEqual([v.value.location for v in evidence],
                         ["record:2:column:1", "record:2:column:2",
                          "record:2:column:2", "record:2:column:1"])
        self.assertEqual({v.source.path.name for v in evidence}, {"first.csv", "second.csv"})

    def test_duplicate_policy_is_explicit(self):
        data = b"team,amount\nA,3\n"
        reads = self.read((("a.csv", data), ("b.csv", data)))
        for include, total in ((False, 3), (True, 6)):
            report = group_csv(reads, group_column="team", amount_column="amount",
                               include_identical=include)
            self.assertTrue(report.complete)
            self.assertEqual(report.groups[0].total, total)
            self.assertEqual([s.path.name for s in report.duplicates[0]], ["a.csv", "b.csv"])
        with self.assertRaisesRegex(ValueError, "explicit_table_schema_required"):
            group_csv(reads, group_column="team", amount_column="amount", include_identical=None)

    def test_invalid_rows_and_sources_are_not_success(self):
        reads = self.read((("mixed.csv", b"team,amount\nA,5\nA,NaN\nB\n\nC,1e9999\n"),
                           ("header.csv", b"team,team\nA,2\n"),
                           ("unreadable.csv", b"\xff"),
                           ("other.txt", b"not a table")))
        report = group_csv(reads, group_column="team", amount_column="amount",
                           include_identical=True)
        self.assertFalse(report.complete)
        self.assertEqual(report.groups[0].total, 5)
        self.assertEqual([p.reason for p in report.problems],
                         ["invalid_number", "ragged_record", "ragged_record", "invalid_number",
                          "ambiguous_header", "unreadable_text", "not_csv"])
        self.assertEqual([p.record for p in report.problems[:4]], [3, 4, 5, 6])

    def test_literal_search_retains_original_coordinates(self):
        reads = self.read((("a.txt", "ilk\nAnkara".encode()),
                           ("b.csv", "şehir\nANKARA".encode())))
        found = literal_matches(reads, "ankara")
        self.assertTrue(found.complete)
        found = found.matches
        self.assertEqual([(v.source.path.name, v.value.location) for v in found],
                         [("a.txt", "line:2"), ("b.csv", "record:2:column:1")])
        self.assertEqual(len({v.digest for v in found}), 2)

    def test_search_partial_and_empty_input_are_not_success(self):
        reads = self.read((("a.txt", b"Ankara"), ("bad.txt", b"\xff")))
        result = literal_matches(reads, "ankara")
        self.assertEqual([hit.value.text for hit in result.matches], ["Ankara"])
        self.assertFalse(result.complete)
        self.assertEqual(result.failures[0].source.path.name, "bad.txt")
        self.assertEqual(result.failures[0].reason, "unreadable_text")
        with self.assertRaisesRegex(ValueError, "observed_documents_required"):
            literal_matches((), "ankara")

    def test_header_only_reports_explain_no_data_and_cannot_be_saved(self):
        paths = (self.root / "a.csv", self.root / "b.csv")
        for path in paths:
            path.write_bytes(b"team,amount\n")
        for operation in CsvOperation:
            with self.subTest(operation=operation):
                fields = () if operation is CsvOperation.COMBINE else ("team", "amount")
                binding = CsvReportRead(select_csv_report(paths, *fields, operation=operation))
                preview = read_csv_report_preview(binding)
                self.assertIn("geçerli veri satırı yok", preview)
                self.assertIn("a.csv", preview)
                self.assertIn("b.csv", preview)
                self.assertIsNone(binding.preview)
                self.assertFalse(tuple(self.root.glob("*.json")))

    def test_matching_rows_can_still_be_saved_as_a_comparison(self):
        paths = (self.root / "a.csv", self.root / "b.csv")
        for path in paths:
            path.write_bytes(b"team,amount\nA,2\n")
        binding = CsvReportRead(select_csv_report(paths, "team", "amount", operation=CsvOperation.COMPARE))
        preview = read_csv_report_preview(binding)
        self.assertIn("Durum: Tam", preview)
        self.assertIn("0 farklı değer grubu", preview)
        self.assertIsNotNone(binding.preview)

    def test_empty_table_input_is_not_success(self):
        with self.assertRaisesRegex(ValueError, "observed_documents_required"):
            group_csv((), group_column="team", amount_column="amount", include_identical=True)
