"""Reject ambiguous coordinates before they reach a document result."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jarvis.documents.document_versions import coordinate_index
from jarvis.file_identity import FileObservationError, select_file
from jarvis.documents.structured_documents import read_document


class DocumentCoordinateTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def doc(self, name, raw):
        path = self.root / name
        path.write_bytes(raw)
        return read_document(select_file(path), byte_budget=len(raw))

    def test_coordinate_index_binds_source_and_rejects_duplicates(self):
        doc = self.doc("v.txt", b"a\n")
        index = coordinate_index(doc)
        self.assertEqual(index["line:1"].source, doc.source)
        self.assertEqual(index["line:1"].value.text, "a")
        with self.assertRaisesRegex(FileObservationError, "ambiguous_source_coordinate"):
            coordinate_index(replace(doc, values=doc.values * 2))
