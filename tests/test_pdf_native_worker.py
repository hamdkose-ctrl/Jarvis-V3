import io
import unittest

from jarvis.pdf_native_worker import _PdfSlice, read_control, text_result
from jarvis.pdf_protocol import PdfCommand, write_request


class PdfNativeWorkerTests(unittest.TestCase):
    def test_wire_reads_only_declared_source_and_rejects_extra_bytes(self):
        wire = io.BytesIO()
        write_request(wire, PdfCommand("read", 1, 2), io.BytesIO(b"%PDF-"),
                      source_size=5, max_input_bytes=5)
        raw = wire.getvalue()
        command, size = read_control(io.BytesIO(raw), 5)
        self.assertEqual((command, size), (PdfCommand("read", 1, 2), 5))
        with self.assertRaises(ValueError):
            read_control(io.BytesIO(raw), 4)
        with self.assertRaises(ValueError):
            read_control(io.BytesIO(raw + b"extra"), 5)

    def test_pdfium_source_cannot_seek_into_control_header(self):
        stream = io.BytesIO(b"header%PDF-")
        stream.seek(6)
        reader = _PdfSlice(stream, 5)
        self.assertEqual(reader.read(2), b"%P")
        self.assertEqual(reader.seek(-2, 2), 3)
        self.assertEqual(reader.read(), b"F-")
        with self.assertRaises(ValueError):
            reader.seek(-1)
        with self.assertRaises(ValueError):
            reader.seek(6)

    def test_find_preserves_turkish_sources_and_unread(self):
        pages = {1: "KIR", 2: "", 3: None, 4: "kır"}
        result = text_result(4, PdfCommand("find", phrase="kır"), 512, pages.get)
        self.assertEqual(result, dict(pageCount=4, coveredThrough=4,
                                     matches=[[1, "KIR"], [4, "kır"]],
                                     unread=[3], noText=[2]))

    def test_range_reports_large_page_as_unread_without_silent_truncation(self):
        pages = {1: "x" * 500, 2: "tail"}
        result = text_result(2, PdfCommand("read", 1, 2), 128, pages.get)
        self.assertEqual(result, dict(pageCount=2, pages=[[2, "tail"]], unread=[1]))
        with self.assertRaises(ValueError):
            text_result(2, PdfCommand("read", 1, 3), 128, pages.get)

    def test_find_reports_partial_coverage_if_matching_page_wont_fit(self):
        pages = {1: "a", 2: "a" * 500, 3: "a"}
        result = text_result(3, PdfCommand("find", phrase="a"), 128, pages.get)
        self.assertEqual(result["coveredThrough"], 1)
        self.assertEqual(result["matches"], [[1, "a"]])
