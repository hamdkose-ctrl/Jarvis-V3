"""15.3 compare explicit keys across real selected files; never choose a winner."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jarvis.documents.document_analysis import compare_keyed_tables
from jarvis.file_identity import select_file
from jarvis.documents.structured_documents import read_documents


class KeyedTableTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def read(self, files):
        selections = []
        for name, data in files:
            path = self.root / name
            path.write_bytes(data)
            selections.append(select_file(path))
        return read_documents(selections, byte_budget=100000)

    def compare(self, reads):
        return compare_keyed_tables(reads, key_column="id", value_column="price")

    def test_csv_combine_keeps_identical_rows_and_formula_text_inert(self):
        from jarvis.documents.document_analysis import combine_csv

        reads = self.read((("one.csv", b"id,value\nA,=1+1\n"),
                           ("two.csv", b"id,value\nA,=1+1\n")))
        result = combine_csv(reads)
        self.assertTrue(result.complete)
        self.assertEqual([(row.source.path.name, row.record, row.cells[1].text) for row in result.rows],
                         [("one.csv", 2, "=1+1"), ("two.csv", 2, "=1+1")])

    def test_csv_combine_no_compatible_rows_disables_save(self):
        from jarvis.document_report import CsvOperation, CsvReportRead, select_csv_report, read_csv_report_preview

        self.read((("one.csv", b"id,id\n1,2\n"), ("two.csv", b"\xff")))
        selected = select_csv_report((self.root / "one.csv", self.root / "two.csv"),
                                     operation=CsvOperation.COMBINE)
        binding = CsvReportRead(selected)
        preview = read_csv_report_preview(binding)
        self.assertIn("ambiguous_header", preview)
        self.assertIn("unreadable_text", preview)
        self.assertIsNone(binding.preview)

    def test_real_conflict_across_reordered_columns_and_rows(self):
        reads = self.read((("old.csv", b"id,price\nA,10\nB,20\n"),
                           ("new.csv", b"price,id\n20,B\n12,A\n")))
        result = self.compare(reads)
        self.assertTrue(result.complete)
        self.assertEqual([g.key for g in result.conflicts], ["A"])
        rows = result.conflicts[0].rows
        self.assertEqual([(r.value.source.path.name, r.value.value.location,
                           r.value.value.text) for r in rows],
                         [("old.csv", "record:2:column:2", "10"),
                          ("new.csv", "record:3:column:1", "12")])
        self.assertEqual(rows[1].key.value.location, "record:3:column:2")
        self.assertEqual(len(result.groups[1].rows), 2)
        self.assertIn("literal_values_not_semantic_contradiction", result.limitations)

    def test_duplicate_keys_are_not_silently_overwritten(self):
        result = self.compare(self.read((("a.csv", b"id,price\nA,10\nA,11\n"),
                                         ("b.csv", b"id,price\nA,10\n"))))
        self.assertEqual([r.value.value.text for r in result.conflicts[0].rows],
                         ["10", "11", "10"])
        self.assertTrue(result.complete)

    def test_unreadable_missing_and_blank_values_visible(self):
        result = self.compare(self.read((("a.csv", b"id,price\nA,10\nB,\n,20\nC\n"),
                                         ("b.csv", b"other,price\nA,5\n"),
                                         ("bad.csv", b"\xff"))))
        self.assertFalse(result.complete)
        self.assertEqual([g.key for g in result.groups], ["A"])
        self.assertEqual([s.status for s in result.sources],
                         ["analyzed", "rejected_table", "read_failed"])
        self.assertEqual([p.reason for p in result.problems],
                         ["invalid_comparison_value", "invalid_key", "ragged_record",
                          "required_column_missing", "unreadable_text"])

    def test_literal_keys_and_values_not_inferred_or_normalized(self):
        result = self.compare(self.read((("a.csv", b"id,price\n001,1\n1,1.00\n"),
                                         ("b.csv", b"id,price\n001,1.0\n"))))
        self.assertEqual([g.key for g in result.groups], ["001", "1"])
        self.assertEqual([g.key for g in result.conflicts], ["001"])
        with self.assertRaisesRegex(ValueError, "explicit_table_schema_required"):
            compare_keyed_tables((), key_column="id", value_column="id")

    def test_empty_input_is_not_success(self):
        with self.assertRaisesRegex(ValueError, "observed_documents_required"):
            self.compare(())
