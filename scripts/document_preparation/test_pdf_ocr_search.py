"""Counter-tests for isolated selected-PDF OCR fallback."""
import unittest

from jarvis.file_documents import FileObservationError, SourceValue
from wasm_preview_session import PdfFixtureSearchResult, parse_pdf_search_result, render_pdf_search_result
from codec_protocol import digest
from pdf_fixture_search_ocr import merge_ocr_search


def word(page, line, index, text):
    return SourceValue(f"page:{page}:ocr:block:1:paragraph:1:line:{line}:word:{index}:box:1,1,1,1", text, "ocr")


class PdfOcrSearchTests(unittest.TestCase):
    def test_only_candidates_and_only_same_line_are_searched(self):
        base = PdfFixtureSearchResult((SourceValue("page:1", "Gri su", "text"),), 4, 3, False)
        called = []
        def reader(page):
            called.append(page)
            if page == 2:
                return (word(2, 1, 1, "Gri"), word(2, 1, 2, "su"))
            if page == 3:
                return (word(3, 1, 1, "Gri"), word(3, 2, 1, "su"))
            raise FileObservationError("ocr_no_text")
        hits = merge_ocr_search(base, (2, 3, 4), "Gri su", reader)
        self.assertEqual(called, [2, 3, 4])
        self.assertEqual([m.location for m in hits.matches], ["page:1", "page:2:ocr"])
        self.assertEqual(hits.unsearched_pages, 1)
        self.assertIn("OCR", render_pdf_search_result(hits))

    def test_wrong_page_evidence_does_not_reduce_unknown_coverage(self):
        base = PdfFixtureSearchResult((), 4, 2, False)
        result = merge_ocr_search(base, (2,), "Gri", lambda _: (word(3, 1, 1, "Gri"),))
        self.assertEqual(result, base)

    def test_ocr_resource_cap_preserves_partial_coverage(self):
        base = PdfFixtureSearchResult((), 5, 5, False)
        called = []
        result = merge_ocr_search(base, (1, 2, 3, 4, 5), "none",
                                  lambda p: called.append(p) or (word(p, 1, 1, "text"),))
        self.assertEqual(called, [1, 2, 3])
        self.assertEqual((result.matches, result.unsearched_pages), ((), 2))

    def test_transport_parser_accepts_ocr_but_rejects_duplicate_page(self):
        flags = ["query:" + digest(b"Gri"), "pages:3", "unsearched:0"]
        rows = [{"location": "page:2:ocr", "kind": "text", "text": "Gri"}]
        self.assertEqual(parse_pdf_search_result(rows, flags, "Gri").matches[0].location, "page:2:ocr")
        with self.assertRaises(FileObservationError):
            parse_pdf_search_result([{"location":"page:2","kind":"text","text":"Gri"}, *rows], flags, "Gri")

    def test_search_receipt_binds_native_match_on_page_200(self):
        flags = ["query:" + digest(b"Gri"), "pages:200", "unsearched:1",
                 "ocr_candidates:199"]
        rows = [{"location": "page:200", "kind": "text", "text": "Gri"}]
        result = parse_pdf_search_result(rows, flags, "Gri")
        self.assertEqual((result.page_count, result.unsearched_pages), (200, 1))
        self.assertEqual(result.matches[0].location, "page:200")
        for bad_flags, bad_rows in (
            ([flags[0], "pages:201", "unsearched:1", flags[3]], rows),
            ([*flags[:3], "ocr_candidates:200"], rows),
            (flags, [{**rows[0], "location": "page:201"}]),
        ):
            with self.subTest(flags=bad_flags, rows=bad_rows), self.assertRaises(FileObservationError):
                parse_pdf_search_result(bad_rows, bad_flags, "Gri")
