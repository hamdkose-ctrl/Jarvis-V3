import unittest
from datetime import datetime, timezone

from jarvis.research_draft import (CitationRole, DateRole, ResearchHistory, bind_research_draft,
                                   new_search_candidates, render_research_draft)
from jarvis.web_evidence import PageObservation


NOW = datetime(2026, 12, 16, tzinfo=timezone.utc)


def page(text, url="https://example.invalid/news"):
    return PageObservation(url, "doc-1", NOW, text)


def citation(source, quote, role="support"):
    return dict(role=role, source=source, quote=quote)


def draft(findings=(), dates=(), gaps=(), queries=()):
    return dict(findings=list(findings), dates=list(dates), gaps=list(gaps), queries=list(queries))


def finding(*citations):
    return dict(statement="Önerilen bulgu", citations=list(citations))


class ResearchDraftTests(unittest.TestCase):
    def test_support_and_conflict_remain_separate_model_proposals(self):
        a = page("İlk veri: 12.")
        b = page("İkinci veri: 15.", "https://other.invalid/news")
        raw = draft([finding(citation(1, "12"), citation(2, "15", "contradiction"))],
                    gaps=["Farkın nedeni bilinmiyor"], queries=["ölçüm yöntemleri"])
        result = bind_research_draft(raw, (a, b))
        first, second = result.findings[0].citations
        self.assertEqual(first.role, CitationRole.SUPPORT)
        self.assertEqual(second.role, CitationRole.CONTRADICTION)
        self.assertEqual(first.span.extract(a), "12")
        self.assertEqual(second.span.extract(b), "15")
        self.assertEqual(result.gaps, ("Farkın nedeni bilinmiyor",))
        self.assertEqual(result.queries, ("ölçüm yöntemleri",))

    def test_date_roles_keep_literal_mentions_without_inferred_date(self):
        a = page("Olay: 14 Aralık. Yayın: 15 Aralık.")
        result = bind_research_draft(draft(dates=[citation(1, "14 Aralık", "event"),
                                                 citation(1, "15 Aralık", "publication")],
                                           gaps=["Yıl bilinmiyor"]), (a,))
        self.assertEqual(tuple(d.role for d in result.dates), (DateRole.EVENT, DateRole.PUBLICATION))
        self.assertEqual(tuple(d.span.extract(a) for d in result.dates), ("14 Aralık", "15 Aralık"))

    def test_unknown_or_stale_observations_and_fabricated_quotes_rejected(self):
        a = page("Değer 12")
        b = page("Değer 15")
        good = citation(1, "12")
        for wrong in (good | {"quote": "13"}, good | {"source": 0},
                      good | {"source": 2}, good | {"source": True},
                      good | {"fingerprint": b.fingerprint}):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                bind_research_draft(draft([finding(wrong)]), (a,))
        with self.assertRaises(ValueError):
            bind_research_draft(draft([finding(good)]), (b,))

    def test_exact_quote_location_rejects_repeated_and_overlapping_matches(self):
        from jarvis.web_evidence import SourceSpan
        a = page("İstanbul 😀 12. 12. aaa")
        for quote in ("12", "aa"):
            with self.subTest(quote=quote), self.assertRaisesRegex(ValueError, "ambiguous source quote"):
                bind_research_draft(draft([finding(citation(1, quote))]), (a,))
        start = a.text.rindex("12")
        window = SourceSpan(a.fingerprint, start, start + 3)
        result = bind_research_draft(draft([finding(citation(1, "12"))]), (a,), selected=(window,))
        span = result.findings[0].citations[0].span
        self.assertEqual((span.start, span.end, span.fingerprint), (start, start + 2, a.fingerprint))
        self.assertEqual(span.extract(a), "12")
        # Old offset format is not accepted in parallel.
        with self.assertRaises(ValueError):
            bind_research_draft(draft([finding({"role": "support", "fingerprint": a.fingerprint,
                "start": start, "end": start + 2, "quote": "12"})]), (a,))

    def test_duplicate_and_uncited_findings_are_rejected(self):
        a = page("12")
        good = citation(1, "12")
        for raw in (draft([finding()]), draft([finding(good, good)]),
                    draft([finding(good, good | {"role": "contradiction"})]),
                    draft(dates=[good | {"role": "event"}] * 2, gaps=["eksik"])):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                bind_research_draft(raw, (a,))
        with self.assertRaises(ValueError):
            bind_research_draft(draft([finding(good)]), (a, a))

    def test_empty_or_incomplete_research_cannot_be_marked_complete(self):
        for raw in (draft(), draft(queries=["arama"]), draft(gaps=[" "]),
                    draft(gaps=["eksik"]) | {"complete": True}):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                bind_research_draft(raw, ())
        self.assertEqual(bind_research_draft(draft(gaps=["Kaynak okunamadı"],
                                                   queries=["başka kaynak"]), ()).findings, ())

    def test_invalid_roles_shapes_and_oversized_proposals_rejected(self):
        a = page("12")
        good = citation(1, "12")
        for raw in (draft([finding(good | {"role": "verified"})]),
                    draft([finding(good | {"role": True})]),
                    draft([finding(good | {"url": a.url})]),
                    draft([finding(good)]) | {"dates": {}},
                    draft(gaps=["x" * 1001]), draft(gaps=["eksik"], queries=["x"] * 17)):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                bind_research_draft(raw, (a,))

    def test_repr_hides_proposed_text_and_source_fingerprints(self):
        a = page("PRIVATE_FIXTURE")
        result = bind_research_draft(draft([finding(citation(1, a.text))], gaps=["PRIVATE_GAP"]), (a,))
        for value in (result, result.findings[0], result.findings[0].citations[0]):
            for secret in (a.text, a.fingerprint, "PRIVATE_GAP", "Önerilen bulgu"):
                self.assertNotIn(secret, repr(value))


    def test_render_shows_literal_urls_dates_conflict_and_gaps(self):
        a = page("Değer 12. Yayın: 15 Aralık.")
        b = page("Değer 15.", "https://other.invalid/news")
        result = bind_research_draft(draft([finding(citation(1, "12"), citation(2, "15", "contradiction"))],
                                           dates=[citation(1, "15 Aralık", "publication")],
                                           gaps=["Eksik yöntem"], queries=["yöntem"]), (a, b))
        output = render_research_draft(result, (a, b))
        for part in ("Araştırma taslağı", "henüz doğrulanmadı", 'Destek önerisi: "12"',
                     'Çelişki önerisi: "15"', 'Yayın tarihi alıntısı: "15 Aralık"',
                     a.url, b.url, NOW.isoformat(), 'Eksik bilgi: "Eksik yöntem"',
                     'Yeni arama önerisi: "yöntem"'):
            self.assertIn(part, output)
        with self.assertRaises(ValueError):
            render_research_draft(result, (a,))

    def test_render_gap_only_and_no_invented_source(self):
        result = bind_research_draft(draft(gaps=["Kaynak okunamadı"]), ())
        output = render_research_draft(result, ())
        self.assertIn("Kaynak okunamadı", output)
        self.assertNotIn("URL:", output)


    def test_followup_preserves_new_queries_and_reports_unread_sources(self):
        history = ResearchHistory(("ilk arama",), ("https://example.invalid/unread",))
        result = bind_research_draft(draft(gaps=["Eksik kaynak"],
            queries=["ilk arama", "ikinci arama", "ikinci arama", "İkinci arama"]), ())
        self.assertEqual(new_search_candidates(result, history), ("ikinci arama", "İkinci arama"))
        output = render_research_draft(result, (), history=history)
        self.assertIn('Okunamayan kaynak: "https://example.invalid/unread"', output)
        self.assertIn('Denenmiş arama: "ilk arama"', output)
        self.assertNotIn('Yeni arama önerisi: "ilk arama"', output)
        self.assertEqual(output.count('Yeni arama önerisi: "ikinci arama"'), 1)
        self.assertIn("henüz doğrulanmadı", output)

    def test_attempted_only_is_not_completion_or_automatic_retry(self):
        result = bind_research_draft(draft(gaps=["Eksik"], queries=["arama"]), ())
        self.assertEqual(new_search_candidates(result, ResearchHistory(("arama",))), ())
        self.assertIn('Eksik bilgi: "Eksik"', render_research_draft(result, (), history=ResearchHistory(("arama",))))

    def test_history_rejects_invalid_and_ambiguous_context(self):
        for args in ((["arama"], ()), (("arama", "arama"), ()), ((" ",), ()),
                     ((), ("file:///private",)), (tuple(str(i) for i in range(65)), ())):
            with self.subTest(args=args), self.assertRaises(ValueError):
                ResearchHistory(*args)


    def test_coverage_does_not_count_copied_text_as_independent(self):
        a = page("Değer 12. Yayın: 15 Aralık.")
        b = page(a.text, "https://other.invalid/news")
        result = bind_research_draft(draft([finding(citation(1, "12"), citation(1, "15 Aralık"),
                                                    citation(2, "12"))]), (a, b))
        output = render_research_draft(result, (a, b))
        self.assertIn("2 gözlem, 2 farklı URL, 2 farklı ana makine, 1 farklı tam metin", output)
        self.assertIn("bağımsız doğrulama sayısı değildir", output)

    def test_coverage_counts_revisions_and_conflict_without_certifying(self):
        a = page("Değer 12.")
        b = page("Değer 15.")
        unrelated = page("Başka içerik", "https://third.invalid/")
        result = bind_research_draft(draft([finding(citation(1, "12"), citation(2, "15", "contradiction"))]),
                                     (a, b, unrelated))
        output = render_research_draft(result, (a, b, unrelated))
        self.assertIn("2 gözlem, 1 farklı URL, 1 farklı ana makine, 2 farklı tam metin", output)
        self.assertIn('Çelişki önerisi: "15"', output)
        self.assertNotIn(unrelated.url, output)


if __name__ == "__main__":
    unittest.main()
