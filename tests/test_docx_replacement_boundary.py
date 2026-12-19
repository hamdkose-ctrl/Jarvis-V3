"""Dependency-free checks for DOCX replacement intent; not parser acceptance."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jarvis.docx_replacement import RunReplacement, prepare_docx_replacement
from jarvis.file_changes import observe_folder
from jarvis.file_documents import select_file, FileObservationError
from jarvis.structured_documents import StructuredLimits


class DocxReplacementBoundaryTests(unittest.TestCase):
    def test_wrong_digest_and_duplicate_edits_rejected_before_parser(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            source = root / "source.docx"
            source.write_bytes(b"not opened by parser")
            selected = select_file(source)
            kwargs = dict(expected_digest="wrong", byte_budget=100,
                          output_budget=100, limits=StructuredLimits(1000, 10, 10, 100, 1))
            edit = RunReplacement(1, 1, "before", "after")
            for edits, reason in (((edit, edit), "duplicate_docx_edit"),
                                  ((edit,), "docx_source_digest_changed")):
                with self.subTest(reason=reason):
                    with self.assertRaisesRegex(FileObservationError, reason):
                        prepare_docx_replacement(selected, edits, observe_folder(root),
                                                 "copy.docx", **kwargs)
            self.assertEqual(source.read_bytes(), b"not opened by parser")
            self.assertFalse((root / "copy.docx").exists())
