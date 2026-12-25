"""The local PDF renderer may only consume/return bounded, typed frames."""

import importlib
from io import BytesIO
import json
import struct
from types import SimpleNamespace
import unittest


def response(**value):
    payload = json.dumps(value, ensure_ascii=False).encode()
    return BytesIO(struct.pack("<I", len(payload)) + payload)


class PdfProtocolTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec("jarvis.pdf_protocol"),
                             "protected renderer requires a private PDF wire contract")
        self.protocol = importlib.import_module("jarvis.pdf_protocol")

    def test_request_contains_no_path_and_preserves_literal_query(self):
        command = self.protocol.PdfCommand("find", phrase="YÜKLENİCİ %_%")
        source = SimpleNamespace(path=r"C:\Private\confidential.pdf")
        target = BytesIO()
        self.protocol.write_request(target, command, BytesIO(b"exact"), source_size=5,
                                    max_input_bytes=5)
        raw = target.getvalue()
        n, = struct.unpack("<I", raw[:4])
        self.assertEqual(json.loads(raw[4:4+n]),
                         {"kind": "find", "first": None, "last": None, "phrase": "YÜKLENİCİ %_%",
                          "sourceBytes": 5})
        self.assertEqual(raw[4+n:], b"exact")
        self.assertNotIn(str(source.path).encode(), raw)

    def test_refuses_input_over_budget_without_writing_anything(self):
        target = BytesIO()
        with self.assertRaises(ValueError):
            self.protocol.write_request(target, self.protocol.PdfCommand("read", 1, 1),
                                        BytesIO(b"12345"), source_size=5, max_input_bytes=4)
        self.assertEqual(target.getvalue(), b"")

    def test_reads_all_requested_numbers_or_marks_unread(self):
        command = self.protocol.PdfCommand("read", 2, 4)
        good = response(pageCount=6, pages=[[2, "2"], [4, ""]], unread=[3])
        result = self.protocol.read_response(good, command, max_result_bytes=300, max_pixels=0)
        self.assertEqual(result.pages, ((2, "2"), (4, "")))
        self.assertEqual(result.unread, (3,))
        for pages, unread in (([[2, "2"]], [3]), ([[1, "outside"], [2, "2"]], [3]),
                              ([[2, "2"], [3, "same page"]], [3])):
            with self.subTest(pages=pages, unread=unread), self.assertRaises(ValueError):
                self.protocol.read_response(response(pageCount=6, pages=pages, unread=unread),
                                            command, max_result_bytes=300, max_pixels=0)

    def test_search_proof_distinguishes_partial_scan_and_false_match(self):
        command = self.protocol.PdfCommand("find", phrase="YÜKLENİCİ")
        good = response(pageCount=6, coveredThrough=4, matches=[[2, "yüklenici işi"]], unread=[3])
        result = self.protocol.read_response(good, command, max_result_bytes=500, max_pixels=0)
        self.assertEqual(result.covered_through, 4)
        self.assertEqual(result.matches, ((2, "yüklenici işi"),))
        self.assertFalse(result.complete)
        bad = response(pageCount=6, coveredThrough=4, matches=[[2, "yuklenici işi"]], unread=[])
        with self.assertRaises(ValueError):
            self.protocol.read_response(bad, command, max_result_bytes=500, max_pixels=0)

    def test_refuses_out_of_budget_or_wrong_page_bitmap(self):
        command = self.protocol.PdfCommand("render", 2, 2)
        for options in ({"page": 3, "width": 1, "height": 1, "rgb": "////"},
                        {"page": 2, "width": 999, "height": 999, "rgb": "////"},
                        {"page": 2, "width": 1, "height": 1, "rgb": "////AAAA"}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.protocol.read_response(response(pageCount=6, **options), command,
                                            max_result_bytes=300, max_pixels=4)
        preview = self.protocol.read_response(
            response(pageCount=6, page=2, width=1, height=1, rgb="////"), command,
            max_result_bytes=300, max_pixels=4)
        self.assertEqual(preview.rgb, b"\xff\xff\xff")

    def test_truncated_oversized_and_extra_fields_are_rejected(self):
        command = self.protocol.PdfCommand("find", phrase="metin")
        for frame in (BytesIO(struct.pack("<I", 2**31)), BytesIO(struct.pack("<I", 3) + b"{"),
                      response(pageCount=3, matches=[], unread=[], coveredThrough=3,
                               url="file:///private.pdf")):
            with self.assertRaises(ValueError):
                self.protocol.read_response(frame, command, max_result_bytes=100, max_pixels=0)
