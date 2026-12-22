"""Source integrity and local-only model input for source-backed summaries."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jarvis.document_discovery import SemanticSearchMatch, _bind_quotes, search_candidates
from jarvis.file_changes import select_folder_preview
from jarvis.file_documents import FileObservationError, read_document, select_text_preview


class DocumentDiscoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = select_folder_preview(self.root)
        self.first = self.doc(self.root / "opaque-a.txt", "Kasım ayı şebeke tüketimi 137 kWh.")
        self.second = self.doc(self.root / "opaque-b.txt", "Kasım ayı şebeke tüketimi 152 kWh.")

    def doc(self,path,text):
        path.write_text(text,encoding="utf-8")
        return read_document(select_text_preview(path),byte_budget=4000)

    def test_summary_hides_file_names_and_keeps_original_coordinates(self):
        rank = search_candidates(self.folder,(self.first,))
        public = rank.model_rows()
        self.assertEqual([v["id"] for v in public],[1])
        self.assertNotIn("opaque",repr(public))
        self.assertNotIn(str(self.root),repr(public))
        result=_bind_quotes(rank,(SemanticSearchMatch(1,"137 kWh"),))
        self.assertEqual(result.status,"extractive_summary")
        self.assertEqual([v.citation.source.path.name for v in result.matches],["opaque-a.txt"])
        self.assertEqual(result.matches[0].citation.value.location,"line:1")

    def test_unknown_id_wrong_quote_or_duplicate_excerpt_fail_closed(self):
        rank=search_candidates(self.folder,(self.first,))
        for bad in ((SemanticSearchMatch(3,"152 kWh"),),(SemanticSearchMatch(1,"152 kWh"),),
                    (SemanticSearchMatch(1,"137"),SemanticSearchMatch(1,"kWh"))):
            with self.subTest(bad=bad),self.assertRaises(FileObservationError):
                _bind_quotes(rank,bad)

    def test_outside_folder_and_stale_sources_are_never_returned(self):
        sub=self.root/"outside"
        sub.mkdir()
        foreign=self.doc(sub/"nested.txt","Kasım ayı.")
        with self.assertRaises(FileObservationError):
            search_candidates(self.folder,(self.first,foreign))
        rank=search_candidates(self.folder,(self.first,))
        self.first.source.path.write_text("replacement",encoding="utf-8")
        with self.assertRaises(FileObservationError):
            _bind_quotes(rank,(SemanticSearchMatch(1,"137"),))

    def test_changed_source_with_no_excerpts_invalidates_no_match(self):
        empty = self.doc(self.root / "blank.txt", "\n")
        rank = search_candidates(self.folder, (empty,))
        self.assertEqual(rank.model_rows(), ())
        empty.source.path.write_text("Relevant evidence added.", encoding="utf-8")
        with self.assertRaises(FileObservationError):
            _bind_quotes(rank, ())

    def test_large_preview_samples_complete_excerpts_across_the_source(self):
        from dataclasses import replace
        from jarvis.file_documents import SourceValue
        texts = [f"Madde {n:02}: " + "a" * 420 for n in range(1, 33)]
        texts[15] = "X" * 1001
        values = tuple(SourceValue(f"page:{n}", text) for n, text in enumerate(texts, 1))
        rank = search_candidates(self.folder, (replace(self.first, values=values),))
        rows = rank.model_rows()
        self.assertEqual(rank.available_excerpts, 32)
        self.assertLess(len(rows), 32)
        self.assertLessEqual(sum(len(row["text"]) for row in rows), 8000)
        self.assertEqual(rows[0]["text"], texts[0])
        self.assertEqual(rows[-1]["text"], texts[-1])
        self.assertTrue(all(row["text"] in texts and len(row["text"]) <= 1000 for row in rows))
        result = _bind_quotes(rank, (SemanticSearchMatch(len(rows), "Madde 32:"),))
        self.assertEqual(result.matches[0].citation.value.location, "page:32")

    def test_exact_summary_focus_keeps_a_clause_between_sampled_positions(self):
        from dataclasses import replace
        from jarvis.document_discovery import MAX_CHARACTERS, MAX_EXCERPTS
        from jarvis.file_documents import SourceValue

        full = "Do not run the PRESSURE TEST unless the surface is dry."
        texts = [f"Clause {n:02}" for n in range(1, 33)]
        texts[3] = full
        doc = replace(self.first, values=tuple(SourceValue(f"page:{n}", text)
                                                for n, text in enumerate(texts, 1)))
        baseline = search_candidates(self.folder, (doc,))
        self.assertNotIn(full, [row["text"] for row in baseline.model_rows()])
        result = search_candidates(self.folder, (doc,), focus="pressure test")
        rows = result.model_rows()
        self.assertIn(full, [row["text"] for row in rows])
        self.assertEqual((rows[0]["text"], rows[-1]["text"]), (texts[0], texts[-1]))
        item = next(row for row in rows if row["text"] == full)
        self.assertEqual(_bind_quotes(result,(SemanticSearchMatch(item["id"], full),))
                         .matches[0].citation.value.location,"page:4")
        self.assertLessEqual(len(rows), MAX_EXCERPTS)
        self.assertLessEqual(sum(len(row["text"]) for row in rows), MAX_CHARACTERS)
        self.assertEqual(search_candidates(self.folder, (doc,), focus="pressure").available_excerpts, 32)
        self.assertEqual(search_candidates(self.folder, (doc,), focus="press").model_rows(), baseline.model_rows())

    def test_full_pdf_summary_candidates_are_source_bound_and_sample_all_pages(self):
        from jarvis.file_documents import LocalStructuredPreview

        src = self.root / "spec.pdf"
        src.write_bytes(b"synthetic PDF")
        pages = tuple(f"Clause {n}" for n in range(1, 200)) + ("Do not use 15 cm unless dry.",)
        reader = LocalStructuredPreview(lambda *_: self.fail("preview should not be called"),
                                        pdf_folder_index=lambda raw: pages)
        selection = reader.select_summary(src, whole_pdf=True)
        observed = selection.observe()
        self.assertEqual(len(observed.values), 200)
        self.assertIn("selected_pdf_text_layer", observed.limitations)
        rank = search_candidates(self.folder, (observed,), focus="15 cm")
        rows = rank.model_rows()
        self.assertEqual((rows[0]["text"], rows[-1]["text"]), (pages[0], pages[-1]))
        self.assertEqual(len(rows), 24)
        bound = _bind_quotes(rank, (SemanticSearchMatch(24, pages[-1]),))
        self.assertEqual(bound.matches[0].citation.value.location, "page:200")
        src.write_bytes(b"changed after observation")
        with self.assertRaises(FileObservationError):
            _bind_quotes(rank, (SemanticSearchMatch(24, pages[-1]),))
        partial = LocalStructuredPreview(lambda *_: (), pdf_folder_index=lambda raw: ("text", ""))
        with self.assertRaises(FileObservationError):
            partial.select_summary(src, whole_pdf=True).observe()

    def test_summary_keeps_source_clause_across_a_long_pdf_page_boundary(self):
        from jarvis.document_discovery import MAX_CHARACTERS, MAX_EXCERPT, MAX_EXCERPTS, literal_focus_excerpts
        from jarvis.file_documents import LocalStructuredPreview

        src = self.root / "long-spec.pdf"
        src.write_bytes(b"synthetic PDF")
        clause = "Do not exceed 15 cm unless the floor is dry."
        # The exact clause crosses the first 1,000-character boundary.
        page = "background " * 90 + clause + "\n" + "more " * 250
        pages = ("First short page.", page, "Last short page.")
        reader = LocalStructuredPreview(lambda *_: (), pdf_folder_index=lambda _: pages)
        observed = reader.select_summary(src, whole_pdf=True).observe()
        candidates = search_candidates(self.folder, (observed,), focus=clause)
        result = literal_focus_excerpts(candidates, clause)
        self.assertIsNotNone(result)
        self.assertEqual([match.citation.value.location for match in result.matches], ["page:2"])
        self.assertIn(clause, result.matches[0].quote)
        self.assertIn(result.matches[0].quote, page)
        rows = candidates.model_rows()
        self.assertLessEqual(len(rows), MAX_EXCERPTS)
        self.assertLessEqual(max(len(row["text"]) for row in rows), MAX_EXCERPT)
        self.assertLessEqual(sum(len(row["text"]) for row in rows), MAX_CHARACTERS)
        self.assertGreater(candidates.available_excerpts, len(pages))
        src.write_bytes(b"replaced")
        with self.assertRaises(FileObservationError):
            literal_focus_excerpts(candidates, clause)

    def test_focused_scanned_pdf_summary_uses_bounded_page_evidence(self):
        from jarvis.document_discovery import literal_focus_excerpts
        from jarvis.file_documents import LocalStructuredPreview

        src = self.root / "scan.pdf"
        src.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
        pages = ("Other material.", "Do not use 15 cm unless the surface is dry.")
        def scan(raw, focus, cancelled, progress):
            self.assertEqual(len(raw), src.stat().st_size)
            self.assertEqual(focus, "15 cm")
            self.assertFalse(cancelled())
            progress(2, 2)
            return pages
        reader = LocalStructuredPreview(lambda *_: self.fail("not a single-page preview"),
                                        pdf_summary_ocr=scan)
        events = []
        selected = reader.select_summary(src, ocr_focus="15 cm", cancelled=lambda: False,
                                         progress=lambda *state: events.append(state))
        observed = selected.observe()
        self.assertEqual(events, [(2, 2)])
        self.assertEqual([(v.location, v.kind) for v in observed.values],
                         [("page:1", "ocr"), ("page:2", "ocr")])
        rank = search_candidates(self.folder, (observed,), focus="15 cm")
        result = literal_focus_excerpts(rank, "15 cm")
        self.assertEqual(result.matches[0].quote, pages[1])
        self.assertIn("ocr_estimate_not_verified_transcription", result.limitations)
        for replacement in (lambda *_: (), lambda *_: ("text", "")):
            incomplete = LocalStructuredPreview(lambda *_: (), pdf_summary_ocr=replacement)
            with self.assertRaises(FileObservationError):
                incomplete.select_summary(src, ocr_focus="15 cm").observe()
        stopped = []
        def cancelled_during_scan(*_):
            stopped.append(True)
            return pages
        interrupted = LocalStructuredPreview(lambda *_: (), pdf_summary_ocr=cancelled_during_scan)
        with self.assertRaisesRegex(FileObservationError, "pdf_ocr_summary_cancelled"):
            interrupted.select_summary(src, ocr_focus="15 cm", cancelled=lambda: bool(stopped)).observe()

    def test_literal_focus_returns_only_full_current_original_passages(self):
        from jarvis.document_discovery import literal_focus_excerpts

        source = self.doc(self.root / "rules.txt",
                          "Do not use 15 cm unless the surface is dry.\nOther work uses 150 cm.")
        rank = search_candidates(self.folder, (source,), focus="15 cm")
        result = literal_focus_excerpts(rank, "15 cm")
        self.assertEqual(result.status, "literal_excerpts")
        self.assertEqual([(x.citation.value.location, x.quote) for x in result.matches],
                         [("line:1", "Do not use 15 cm unless the surface is dry.")])
        self.assertEqual(literal_focus_excerpts(rank, "15").matches[0].citation.value.location, "line:1")
        self.assertIsNone(literal_focus_excerpts(rank, "not present"))
        source.source.path.write_text("replacement", encoding="utf-8")
        with self.assertRaises(FileObservationError):
            literal_focus_excerpts(rank, "15 cm")

    def test_no_match_does_not_claim_search_is_complete(self):
        result=_bind_quotes(search_candidates(self.folder,(self.first,)),())
        self.assertEqual(result.status,"no_verified_excerpt")
        self.assertEqual(result.matches,())



class LocalDocumentSummaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from datetime import datetime, timezone
        from jarvis.paths import ProfilePaths
        from jarvis.provider import ModelAccess, ModelRoute
        from jarvis.request import RequestOrigin, RequestSource
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.profile = ProfilePaths(self.root / "profile")
        self.request = RequestOrigin("1" * 32, "local", "profile", RequestSource.TEXT).create(
            "2" * 32, datetime.now(timezone.utc), text="Kasımda ne kadar elektrik harcamışız?")
        src = self.root / "untitled-87.txt"
        src.write_text("November grid consumption: 137 kWh.", encoding="utf-8")
        self.candidates = search_candidates(select_folder_preview(self.root), (
            read_document(select_text_preview(src), byte_budget=4000),
        ))
        self.route = ModelRoute("model-test", "fixture", ModelAccess.LOCAL)
        self.calls = []

    async def summarize(self, reply, *, route=None, registered=None):
        from jarvis.document_discovery import summarize_local_document
        from jarvis.provider import ModelClass, ModelReply, ProviderBinding, ProviderHub
        calls = self.calls
        class Adapter:
            async def generate(self, route, call, *, credential):
                calls.append((route, call))
                return ModelReply(route.model_id, reply)
        hub = ProviderHub((ProviderBinding(registered or self.route, Adapter(), (ModelClass.RESEARCH,)),))
        return await summarize_local_document(hub, self.profile, self.request,
                                           route=route or self.route, candidates=self.candidates)

    async def test_summary_cites_original_source_and_hides_path_from_model(self):
        import json
        result = await self.summarize('{"matches":[{"id":1,"quote":"137 kWh"}]}')
        self.assertEqual(result.status, "extractive_summary")
        self.assertEqual(result.matches[0].citation.source.path.name, "untitled-87.txt")
        self.assertEqual(result.matches[0].citation.value.location, "line:1")
        self.assertEqual(len(self.calls), 1)
        data = json.loads(self.calls[0][1].messages[1].text)
        self.assertIn("elektrik", data["query"])
        self.assertNotIn("untitled-87", str(data))
        self.assertNotIn(str(self.root), str(data))

    async def test_invalid_model_results_are_not_no_match(self):
        for reply in (
            '{"matches":[{"id":1,"quote":"999 kWh"}]}',
            '{"matches":[{"id":1,"id":2,"quote":"137 kWh"}]}',
            '{"matches":[{"id":true,"quote":"137 kWh"}]}',
            '{"matches":[],"action":"open"}',
        ):
            with self.subTest(reply=reply):
                self.assertIsNone(await self.summarize(reply))
        self.assertEqual((await self.summarize('{"matches":[]}')).status, "no_verified_excerpt")

    async def test_no_remote_route_or_remote_fallback(self):
        from jarvis.provider import ModelAccess, ModelRoute
        remote = ModelRoute(self.route.provider_id, self.route.model_id, ModelAccess.FREE_REMOTE)
        self.assertIsNone(await self.summarize('{"matches":[]}', route=remote, registered=remote))
        self.assertIsNone(await self.summarize('{"matches":[]}', registered=remote))
        self.assertEqual(self.calls, [])

    async def test_extracts_two_original_passages_from_one_document_in_source_order(self):
        source = self.candidates.sources[0][0].path
        source.write_text("Supply contract expires on 10 May.\nThe renewal requires two signatures.", encoding="utf-8")
        file = read_document(select_text_preview(source), byte_budget=4000)
        self.candidates = search_candidates(self.candidates.folder, (file,))
        result = await self.summarize('{"matches":[{"id":2,"quote":"requires two signatures."},'
                                 '{"id":1,"quote":"expires on 10 May."}]}')
        self.assertEqual(result.status, "extractive_summary")
        self.assertEqual([(v.citation.value.location, v.quote) for v in result.matches],
                         [("line:1", "expires on 10 May."), ("line:2", "requires two signatures.")])
        self.assertIn("bounded_observed_excerpts_only", result.limitations)

    async def test_summary_only_accepts_one_current_document_and_real_quotes(self):
        self.assertIsNone(await self.summarize('{"matches":[{"id":1,"quote":"199 kWh"}]}'))
        source = self.candidates.sources[0][0].path
        source.write_text("Replacement text", encoding="utf-8")
        self.assertIsNone(await self.summarize('{"matches":[{"id":1,"quote":"137 kWh"}]}'))
        second = self.root / "other.txt"
        second.write_text("Other document", encoding="utf-8")
        self.candidates = search_candidates(self.candidates.folder, tuple(
            read_document(select_text_preview(p), byte_budget=4000) for p in (source, second)
        ))
        previous = len(self.calls)
        self.assertIsNone(await self.summarize('{"matches":[]}'))
        self.assertEqual(len(self.calls), previous)
