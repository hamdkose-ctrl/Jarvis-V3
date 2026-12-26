"""Contract for the PDF worker's selected input, before calling a parser."""

import importlib.util
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


@unittest.skipUnless(os.name == "nt", "explicit Windows file-handle contract")
class PdfInputTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec("jarvis.pdf_input"),
                             "PDF Worker must bind the selected source before opening it")
        from jarvis.pdf_input import open_pdf_input
        self.open_pdf_input = open_pdf_input
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / "selected.PDF"
        self.source.write_bytes(b"%PDF-1.7\nfixture\n")

    def test_one_open_input_supplies_bytes_and_stops_writes(self):
        with self.open_pdf_input(str(self.source)) as (identity, stream):
            self.assertEqual(identity.path, self.source)
            self.assertEqual(stream.tell(), 0)
            self.assertEqual(stream.read(), b"%PDF-1.7\nfixture\n")
            with self.assertRaises(OSError):
                self.source.write_bytes(b"do not overwrite held file")
        self.assertEqual(self.source.read_bytes(), b"%PDF-1.7\nfixture\n")

    def test_open_source_again_must_match_exact_input(self):
        with self.open_pdf_input(str(self.source)) as (identity, _):
            pass
        with self.open_pdf_input(str(self.source), expected=identity) as (again, _):
            self.assertEqual(again, identity)
        self.source.write_bytes(b"%PDF-1.7\nchanged\n")
        with self.assertRaises(OSError):
            with self.open_pdf_input(str(self.source), expected=identity):
                self.fail("same inode with changed content cannot reuse a stored match")

    def test_replacement_with_identical_bytes_and_mtime_is_rejected(self):
        content, stamp = self.source.read_bytes(), self.source.stat()
        with self.open_pdf_input(str(self.source)) as (identity, _):
            pass
        previous = self.source.with_suffix(".bak")
        self.source.rename(previous)
        self.source.write_bytes(content)
        os.utime(self.source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with self.assertRaises(OSError):
            with self.open_pdf_input(str(self.source), expected=identity):
                self.fail("identical replacement cannot reuse a stored match")

    def test_rejects_wrong_suffix_and_non_pdf(self):
        invalid = self.source.with_suffix(".txt")
        invalid.write_bytes(b"%PDF-1.7\n")
        with self.assertRaises(ValueError):
            with self.open_pdf_input(str(invalid)):
                self.fail("only explicitly selected PDF names are accepted")
        self.source.write_bytes(b"not a PDF")
        with self.assertRaises(ValueError):
            with self.open_pdf_input(str(self.source)):
                self.fail("declared extension does not establish a PDF header")

    def test_byte_budget_is_checked_before_handoff(self):
        with self.assertRaises(OSError):
            with self.open_pdf_input(str(self.source), max_bytes=8):
                self.fail("a worker with insufficient capacity must receive no bytes")

    def test_folder_inventory_identity_is_checked_before_content_handoff(self):
        from jarvis.windows_device import WindowsDevice

        initial = WindowsDevice._saved_file_identity(self.source.lstat())
        with self.open_pdf_input(str(self.source), expected_identity=initial) as (identity, _):
            self.assertEqual(identity.file_identity, initial)
        original = self.source.with_suffix(".bak")
        self.source.rename(original)
        self.source.write_bytes(original.read_bytes())
        with self.assertRaisesRegex(OSError, "folder entry was replaced"):
            with self.open_pdf_input(str(self.source), expected_identity=initial):
                self.fail("changed inventory entry must not reach PDFium")
