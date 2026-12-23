"""Mandatory dependency-free preflight checks; candidate engines tested separately."""
from io import BytesIO
from zipfile import ZipFile
import unittest

from jarvis.file_identity import FileObservationError
from jarvis.documents.structured_documents import StructuredLimits, _office_preflight, decode_structured


class StructuredPreflightTests(unittest.TestCase):
    def setUp(self):
        self.limits = StructuredLimits(4096, 8, 32, 4096, 8)

    @staticmethod
    def package(name, data):
        buf = BytesIO()
        with ZipFile(buf, "w") as archive:
            archive.writestr(name, data)
        return buf.getvalue()

    def test_rejects_bad_zip_before_engine(self):
        with self.assertRaisesRegex(FileObservationError, "invalid_office_package"):
            _office_preflight(b"not zip", self.limits)

    def test_rejects_expansion_and_unsafe_xml(self):
        for data, reason in (
                (self.package("word/document.xml", b"x" * 5000), "expanded_budget_exceeded"),
                (self.package("word/document.xml", '<!DOCTYPE a [<!ENTITY b "x">]>'.encode("utf-16")), "unsafe_xml"),
                (self.package("xl/vbaProject.bin", b"x"), "active_or_embedded_package")):
            with self.subTest(reason=reason):
                with self.assertRaisesRegex(FileObservationError, reason):
                    decode_structured(data, ".xlsx", self.limits)

    def test_explicit_limits_required(self):
        with self.assertRaisesRegex(FileObservationError, "structured_limits_required"):
            decode_structured(b"", ".pdf", None)
        with self.assertRaisesRegex(ValueError, "invalid_structured_limits"):
            StructuredLimits(0, 8, 32, 4096, 8)
