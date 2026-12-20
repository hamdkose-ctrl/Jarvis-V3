"""Source integrity, ambiguity, and local-only model input for semantic file shortlist."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jarvis.document_discovery import SemanticSearchMatch, bind_search_matches, search_candidates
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

    def test_model_candidates_hide_file_names_and_results_keep_both_versions(self):
        rank = search_candidates(self.folder,(self.first,self.second))
        public = rank.model_rows()
        self.assertEqual([v["id"] for v in public],[1,2])
        self.assertNotIn("opaque",repr(public))
        self.assertNotIn(str(self.root),repr(public))
        result=bind_search_matches(rank,(SemanticSearchMatch(1,"137 kWh"),SemanticSearchMatch(2,"152 kWh")))
        self.assertEqual(result.status,"ambiguous")
        self.assertEqual([v.citation.source.path.name for v in result.matches],["opaque-a.txt","opaque-b.txt"])
        self.assertEqual(result.matches[0].citation.value.location,"line:1")

    def test_unknown_id_wrong_quote_or_duplicate_file_fail_closed(self):
        rank=search_candidates(self.folder,(self.first,self.second))
        for bad in ((SemanticSearchMatch(3,"152 kWh"),),(SemanticSearchMatch(1,"152 kWh"),),
                    (SemanticSearchMatch(1,"137"),SemanticSearchMatch(1,"kWh"))):
            with self.subTest(bad=bad),self.assertRaises(FileObservationError):
                bind_search_matches(rank,bad)

    def test_outside_folder_and_stale_sources_are_never_returned(self):
        sub=self.root/"outside"
        sub.mkdir()
        foreign=self.doc(sub/"nested.txt","Kasım ayı.")
        with self.assertRaises(FileObservationError):
            search_candidates(self.folder,(self.first,foreign))
        rank=search_candidates(self.folder,(self.first,))
        self.first.source.path.write_text("replacement",encoding="utf-8")
        with self.assertRaises(FileObservationError):
            bind_search_matches(rank,(SemanticSearchMatch(1,"137"),))

    def test_changed_unranked_source_invalidates_the_shortlist(self):
        for proposals in ((), (SemanticSearchMatch(1, "137 kWh"),)):
            with self.subTest(proposals=proposals):
                other = self.doc(self.root / "opaque-b.txt", "Nothing relevant.")
                rank = search_candidates(self.folder, (self.first, other))
                other.source.path.write_text("November electricity consumption 152 kWh.", encoding="utf-8")
                with self.assertRaises(FileObservationError):
                    bind_search_matches(rank, proposals)

    def test_changed_source_with_no_excerpts_invalidates_no_match(self):
        empty = self.doc(self.root / "blank.txt", "\n")
        rank = search_candidates(self.folder, (empty,))
        self.assertEqual(rank.model_rows(), ())
        empty.source.path.write_text("Relevant evidence added.", encoding="utf-8")
        with self.assertRaises(FileObservationError):
            bind_search_matches(rank, ())

    def test_no_match_does_not_claim_search_is_complete(self):
        result=bind_search_matches(search_candidates(self.folder,(self.first,)),())
        self.assertEqual(result.status,"no_verified_match")
        self.assertEqual(result.matches,())



class LocalDocumentRankingTests(unittest.IsolatedAsyncioTestCase):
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

    async def rank(self, reply, *, route=None, registered=None, summary=False, translate_to=None):
        from jarvis.document_discovery import rank_local_candidates, summarize_local_document, translate_local_excerpt
        from jarvis.provider import ModelClass, ModelReply, ProviderBinding, ProviderHub
        calls = self.calls
        class Adapter:
            async def generate(self, route, call, *, credential):
                calls.append((route, call))
                return ModelReply(route.model_id, reply)
        hub = ProviderHub((ProviderBinding(registered or self.route, Adapter(), (ModelClass.RESEARCH,)),))
        if translate_to is not None:
            return await translate_local_excerpt(hub, self.profile, self.request, route=route or self.route,
                                                 candidates=self.candidates, excerpt_id=1, target=translate_to)
        operation = summarize_local_document if summary else rank_local_candidates
        return await operation(hub, self.profile, self.request,
                                           route=route or self.route, candidates=self.candidates)

    async def test_paraphrase_result_cites_original_source_and_hides_path_from_ranker(self):
        import json
        result = await self.rank('{"matches":[{"id":1,"quote":"137 kWh"}]}')
        self.assertEqual(result.status, "candidate")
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
                self.assertIsNone(await self.rank(reply))
        self.assertEqual((await self.rank('{"matches":[]}')).status, "no_verified_match")

    async def test_no_remote_route_or_remote_fallback(self):
        from jarvis.provider import ModelAccess, ModelRoute
        remote = ModelRoute(self.route.provider_id, self.route.model_id, ModelAccess.FREE_REMOTE)
        self.assertIsNone(await self.rank('{"matches":[]}', route=remote, registered=remote))
        self.assertIsNone(await self.rank('{"matches":[]}', registered=remote))
        self.assertEqual(self.calls, [])

    async def test_extracts_two_original_passages_from_one_document_in_source_order(self):
        source = self.candidates.sources[0][0].path
        source.write_text("Supply contract expires on 10 May.\nThe renewal requires two signatures.", encoding="utf-8")
        file = read_document(select_text_preview(source), byte_budget=4000)
        self.candidates = search_candidates(self.candidates.folder, (file,))
        result = await self.rank('{"matches":[{"id":2,"quote":"requires two signatures."},'
                                 '{"id":1,"quote":"expires on 10 May."}]}', summary=True)
        self.assertEqual(result.status, "extractive_summary")
        self.assertEqual([(v.citation.value.location, v.quote) for v in result.matches],
                         [("line:1", "expires on 10 May."), ("line:2", "requires two signatures.")])
        self.assertIn("bounded_observed_excerpts_only", result.limitations)

    async def test_summary_only_accepts_one_current_document_and_real_quotes(self):
        self.assertIsNone(await self.rank('{"matches":[{"id":1,"quote":"199 kWh"}]}', summary=True))
        source = self.candidates.sources[0][0].path
        source.write_text("Replacement text", encoding="utf-8")
        self.assertIsNone(await self.rank('{"matches":[{"id":1,"quote":"137 kWh"}]}', summary=True))
        second = self.root / "other.txt"
        second.write_text("Other document", encoding="utf-8")
        self.candidates = search_candidates(self.candidates.folder, tuple(
            read_document(select_text_preview(p), byte_budget=4000) for p in (source, second)
        ))
        previous = len(self.calls)
        self.assertIsNone(await self.rank('{"matches":[]}', summary=True))
        self.assertEqual(len(self.calls), previous)

    async def test_translation_is_draft_bound_to_original_location(self):
        draft = await self.rank('{"translation":"Kasım ayı şebeke tüketimi: 137 kWh."}', translate_to="tr")
        self.assertEqual(draft.target, "tr")
        self.assertEqual(draft.translation, "Kasım ayı şebeke tüketimi: 137 kWh.")
        self.assertEqual(draft.original.citation.value.location, "line:1")
        self.assertEqual(draft.original.quote, "November grid consumption: 137 kWh.")
        self.assertIn("model_translation_not_verified", draft.limitations)

    async def test_translation_rejects_malformed_reply_and_remote_session(self):
        from jarvis.provider import ModelAccess, ModelRoute
        for reply in ('{"translation":"", "next":"open"}','{"translation":"one","translation":"two"}',
                      '{"translation":"   "}'):
            self.assertIsNone(await self.rank(reply, translate_to="tr"))
        before = len(self.calls)
        remote = ModelRoute(self.route.provider_id, self.route.model_id, ModelAccess.FREE_REMOTE)
        self.assertIsNone(await self.rank('{"translation":"not sent"}', translate_to="tr", route=remote, registered=remote))
        self.assertIsNone(await self.rank('{"translation":"not sent"}', translate_to="zz"))
        self.assertEqual(len(self.calls), before)
