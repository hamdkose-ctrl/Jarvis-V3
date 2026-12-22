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

    def test_pdf_index_receipt_requires_complete_contiguous_pages_and_bound_source(self):
        from sandbox_preview_bridge import PROOF, fixture_input_budget, parse_index_receipt
        from codec_protocol import encode_response
        from jarvis.file_documents import PDF_INDEX_RECEIPT_BYTES
        from wasm_preview_session import parse_pdf_index_result

        flags = ["pdf_index_complete", "pages:2"]
        rows = [{"location": "page:1", "kind": "text", "text": "Intro"},
                {"location": "page:2", "kind": "text", "text": "Pressure test"}]
        self.assertEqual(parse_pdf_index_result(rows, flags), ("Intro", "Pressure test"))
        raw = encode_response(digest(b"sample"), rows, [PROOF,"nonce",*flags],
                              output_budget=PDF_INDEX_RECEIPT_BYTES)
        self.assertEqual(parse_index_receipt(raw, b"sample", "nonce"), ("Intro", "Pressure test"))
        for bad in (rows[:1], [rows[0], {**rows[1], "location":"page:3"}],
                    [rows[0], {**rows[1], "text":""}]):
            with self.assertRaises(FileObservationError):
                parse_pdf_index_result(bad, flags)
        self.assertEqual(fixture_input_budget(".pdf", {"pdf_index":True}), 2 * 1024**2)
        for kind, controls in ((".docx", {"pdf_index":True}), (".pdf", {"pdf_index":False}),
                               (".pdf", {"pdf_index":True,"query":"test"})):
            with self.assertRaises(FileObservationError):
                fixture_input_budget(kind, controls)

    def test_same_page_extra_matches_survive_receipt_with_one_row(self):
        flags = ["query:" + digest(b"Gri"), "pages:1", "unsearched:0", "more_matches"]
        rows = [{"location": "page:1", "kind": "text", "text": "Gri"}]
        result = parse_pdf_search_result(rows, flags, "Gri")
        self.assertTrue(result.more_matches)
        self.assertEqual(len(result.matches), 1)
        with self.assertRaises(FileObservationError):
            parse_pdf_search_result([], flags, "Gri")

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

    def test_explicit_full_scan_reaches_last_physical_page(self):
        base = PdfFixtureSearchResult((), 200, 200, False)
        progress = []
        result = merge_ocr_search(
            base, tuple(range(1, 201)), "son madde",
            lambda p: (word(p, 1, 1, "son madde" if p == 200 else "baska madde"),),
            full=True, progress=lambda done, total: progress.append((done, total)))
        self.assertEqual([m.location for m in result.matches], ["page:200:ocr"])
        self.assertEqual(result.unsearched_pages, 0)
        self.assertEqual(progress, [(i, 200) for i in range(201)])

    def test_full_ocr_index_collects_only_complete_source_bound_pages(self):
        base = PdfFixtureSearchResult((), 3, 3, False)
        def read(page):
            return (word(page, 1, 1, "pressure"), word(page, 2, 1, str(page)))

        captured = []
        result = merge_ocr_search(base, (1, 2, 3), "pressure", read,
                                  full=True, index_pages=captured)
        self.assertEqual(result.unsearched_pages, 0)
        self.assertEqual(captured, ["pressure\n1", "pressure\n2", "pressure\n3"])
        for options, source in (
            ({"full": False}, read),
            ({"full": True, "cancelled": lambda: True}, read),
            ({"full": True}, lambda page: read(1) if page == 2 else read(page)),
        ):
            captured = []
            merge_ocr_search(base, (1, 2, 3), "pressure", source,
                             index_pages=captured, **options)
            self.assertEqual(captured, [])
        captured = []
        mixed = PdfFixtureSearchResult((), 3, 2, False)
        merge_ocr_search(mixed, (2, 3), "pressure", read, full=True, index_pages=captured)
        self.assertEqual(captured, [])

    def test_ocr_index_mode_is_explicit_full_and_source_bound(self):
        from sandbox_preview_bridge import fixture_input_budget
        self.assertEqual(fixture_input_budget(".pdf", {"query":"test","full_ocr":True,"full_index":True}),
                         16 * 1024**2)
        for selector in ({"query":"test","full_index":True},
                         {"query":"test","full_ocr":True,"full_index":1}):
            with self.assertRaises(FileObservationError):
                fixture_input_budget(".pdf", selector)

    def test_selected_ocr_index_reuses_only_complete_unchanged_source(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from sandbox_preview_bridge import fixture_preview
        from unittest.mock import Mock
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            folder = root / "docs"; folder.mkdir()
            pdf = folder / "sample.pdf"; pdf.write_bytes(b"scanned pages")
            index = root / "document-index.sqlite3"
            calls = []
            def decode(suffix, raw, coords, location, **opts):
                calls.append(coords)
                if "ocr_pages" in coords:
                    assert coords["ocr_pages"] == [2], coords
                    return PdfFixtureSearchResult((SourceValue("page:2:ocr", "pressure test"),), 2, 1, False)
                if raw == b"scanned pages":
                    rows = (SourceValue("page:2:ocr", "pressure test"),) if coords["query"] == "pressure" else ()
                    return PdfFixtureSearchResult(rows, 2, 0, False), ("intro", "pressure test")
                return PdfFixtureSearchResult((), 2, 1, False), ()
            def run(query):
                reader = fixture_preview(Mock(), decode)
                selected = reader.select_pdf_full(pdf, query, lambda: False, lambda *a: None, use_index=True)
                from dataclasses import replace
                return replace(selected, index_path=index).read()
            self.assertIn("page:2", run("pressure"))
            self.assertEqual(len(calls), 1)
            self.assertIn("2/2", run("unrelated"))
            self.assertEqual(len(calls), 1)
            self.assertIn("page:2", run("pressure"))
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[-1].get("ocr_pages"), [2])
            pdf.write_bytes(b"changed scan")
            self.assertIn("1/2", run("unrelated"))
            self.assertEqual(len(calls), 3)
            self.assertIn("1/2", run("unrelated"))
            self.assertEqual(len(calls), 4)

    def test_targeted_ocr_leaves_skipped_pages_unverified_in_guest(self):
        base = PdfFixtureSearchResult((), 200, 200, False)
        visited = []
        result = merge_ocr_search(base, tuple(range(1, 201)), "pressure",
                                  lambda p: visited.append(p) or (word(p, 1, 1, "pressure"),),
                                  full=True, only_pages=(200,))
        from sandbox_preview_bridge import fixture_input_budget
        for pages in ([], [True], [0], [2, 1], [2, 2], [201]):
            with self.assertRaises(FileObservationError):
                fixture_input_budget(".pdf", {"query":"test","full_ocr":True,"ocr_pages":pages})
        self.assertEqual(fixture_input_budget(".pdf", {"query":"test","full_ocr":True,"ocr_pages":[200]}),
                         16 * 1024**2)
        self.assertEqual(visited, [200])
        self.assertEqual(result.unsearched_pages, 199)
        self.assertEqual(result.matches[0].location, "page:200:ocr")
        with self.assertRaises(FileObservationError):
            merge_ocr_search(base, tuple(range(1, 200)), "pressure", lambda p: (),
                             full=True, only_pages=(199,))

    def test_cancel_and_unreadable_pages_never_count_as_searched(self):
        base = PdfFixtureSearchResult((), 200, 200, False)
        visited = []
        def read(p):
            visited.append(p)
            if p == 2:
                raise FileObservationError("ocr_no_text")
            return (word(p, 1, 1, "madde"),)
        result = merge_ocr_search(base, tuple(range(1, 201)), "madde", read,
                                  full=True, cancelled=lambda: len(visited) == 4)
        self.assertEqual(visited, [1, 2, 3, 4])
        self.assertEqual([r.location for r in result.matches], ["page:1:ocr", "page:3:ocr", "page:4:ocr"])
        self.assertEqual(result.unsearched_pages, 197)

    def test_only_explicit_full_ocr_gets_larger_input_budget(self):
        from sandbox_preview_bridge import fixture_input_budget

        self.assertEqual(fixture_input_budget(".pdf", {"query": "madde"}), 2 * 1024**2)
        self.assertEqual(fixture_input_budget(".pdf", {"query": "madde", "full_ocr": True}), 16 * 1024**2)
        with self.assertRaises(FileObservationError):
            fixture_input_budget(".pdf", {"query": "madde", "full_ocr": 1})


    def test_multi_phrase_receipt_binds_all_terms_and_the_winning_term(self):
        from sandbox_preview_bridge import fixture_input_budget
        from wasm_preview_session import parse_pdf_alternatives_result, pdf_search_alternatives_bytes

        phrases = ("yangin durdurucu", "firestop sealant", "intumescent mastic")
        group = "queries:" + digest(pdf_search_alternatives_bytes(phrases))
        chosen = "query:" + digest(b"firestop sealant")
        rows = [{"location": "page:2", "kind": "text", "text": "Use firestop sealant."}]
        flags = [chosen, "pages:3", "unsearched:0", group, "matched:1"]
        self.assertEqual(parse_pdf_alternatives_result(rows, flags, phrases)[0], 1)
        self.assertEqual(fixture_input_budget(".pdf", {"query": list(phrases), "native_only": True}), 2 * 1024**2)
        for invalid in ([*flags[:-1], "matched:2"], [*flags[:3], "queries:unbound", "matched:1"]):
            with self.assertRaises(FileObservationError):
                parse_pdf_alternatives_result(rows, invalid, phrases)
        with self.assertRaises(FileObservationError):
            fixture_input_budget(".pdf", {"query": list(phrases), "full_ocr": True})
