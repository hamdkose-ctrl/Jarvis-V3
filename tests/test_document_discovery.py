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

