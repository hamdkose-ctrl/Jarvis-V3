"""The local PDF renderer may only consume/return bounded, typed frames."""

import importlib
from io import BytesIO
import json
import struct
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
        target = BytesIO()
        self.protocol.write_request(target, command, BytesIO(b"exact"), source_size=5,
                                    max_input_bytes=5)
        raw = target.getvalue()
        n, = struct.unpack("<I", raw[:4])
        self.assertEqual(json.loads(raw[4:4+n]),
                         {"kind": "find", "first": None, "last": None, "phrase": "YÜKLENİCİ %_%",
                          "sourceBytes": 5})
        self.assertEqual(raw[4+n:], b"exact")
        self.assertNotIn(b"confidential", raw)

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
        good = response(pageCount=6, coveredThrough=4, matches=[[2, "yüklenici işi"]], unread=[3], noText=[4])
        result = self.protocol.read_response(good, command, max_result_bytes=500, max_pixels=0)
        self.assertEqual(result.covered_through, 4)
        self.assertEqual(result.matches, ((2, "yüklenici işi"),))
        self.assertFalse(result.complete)
        self.assertEqual(result.no_text, (4,))
        bad = response(pageCount=6, coveredThrough=4, matches=[[2, "yuklenici işi"]], unread=[], noText=[])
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
                      response(pageCount=3, matches=[], unread=[], noText=[], coveredThrough=3,
                               url="file:///private.pdf")):
            with self.assertRaises(ValueError):
                self.protocol.read_response(frame, command, max_result_bytes=100, max_pixels=0)

    def test_source_mark_is_bound_to_phrase_and_bitmap_dimensions(self):
        render = self.protocol.PdfCommand("render", 2, 2, "kır")
        fields = dict(pageCount=6, page=2, width=2, height=2, rgb="////////////////")
        result = self.protocol.read_response(
            response(**fields, marks=[[0, 0, 1, 2]]), render, max_result_bytes=500, max_pixels=4)
        self.assertEqual(result.marks, ((0, 0, 1, 2),))
        for marks in ([[0, 0, 3, 2]], [[1, 0, 1, 2]], [[False, 0, 1, 2]], [[0, 0, 1, 2]] * 2):
            with self.subTest(marks=marks), self.assertRaises(ValueError):
                self.protocol.read_response(response(**fields, marks=marks), render,
                                            max_result_bytes=500, max_pixels=4)
        with self.assertRaises(ValueError):
            self.protocol.read_response(response(**fields, marks=[[0, 0, 1, 2]]),
                                        self.protocol.PdfCommand("render", 2, 2),
                                        max_result_bytes=500, max_pixels=4)

    def test_clause_preview_is_bound_to_a_mark_and_neighboring_physical_pages(self):
        command = self.protocol.PdfCommand("render", 24, 24, "1600 m")
        fields = dict(pageCount=198, page=24, width=1, height=1, rgb="////")
        def read(clause, marks):
            return self.protocol.read_response(response(**fields, marks=marks, clause=clause), command,
                                               max_result_bytes=500, max_pixels=4)
        self.assertEqual(read([35, 23, 24], [[0, 0, 1, 1]]).clause, (35, 23, 24))
        for clause, marks in (([35, 23, 24], []), ([35, 22, 24], [[0, 0, 1, 1]]),
                              ([35, 25, 25], [[0, 0, 1, 1]])):
            with self.subTest(clause=clause, marks=marks), self.assertRaises(ValueError):
                read(clause, marks)

    def test_clause_heading_scroll_is_bounded_and_cannot_be_orphaned(self):
        command = self.protocol.PdfCommand("render", 24, 24, "1600 m")

        def read(anchor, clause=True):
            fields = dict(pageCount=198, page=24, width=1, height=1, rgb="////",
                          marks=[[0, 0, 1, 1]], heading_y=anchor)
            if clause:
                fields["clause"] = [35, 23, 24]
            return self.protocol.read_response(response(**fields), command,
                                               max_result_bytes=500, max_pixels=4)
        self.assertEqual(read(820).heading_y, 820)
        for anchor in (True, -1, 1000):
            with self.subTest(anchor=anchor), self.assertRaises(ValueError):
                read(anchor)
        with self.assertRaises(ValueError):
            read(820, clause=False)
