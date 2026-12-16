import unittest
from dataclasses import replace
from datetime import datetime, timezone
from fractions import Fraction

from jarvis.research_draft import bind_analysis_draft, render_analysis_draft
from jarvis.web_evidence import PageObservation


PAGE = PageObservation("https://example.invalid/report", "doc", datetime.now(timezone.utc), "Fiyat 12.")


def payload():
    return {"criteria": [{"name": "fiyat", "basis": "varsayılan ölçek 0–1", "weight": 2},
                         {"name": "kalite", "basis": "varsayılan ölçek 0–1", "weight": 1}],
            "alternatives": [{"name": "A", "scores": [
                {"criterion": "fiyat", "value": 0.1, "explanation": "Ölçülen fiyatın yorumu",
                 "sources": [{"fingerprint": PAGE.fingerprint, "start": 6, "end": 8, "quote": "12"}]},
                {"criterion": "kalite", "value": 0.7, "explanation": "Henüz ölçülmedi", "sources": []}]}],
            "gaps": ["Kalite ölçümü eksik"]}


class AnalysisDraftTests(unittest.TestCase):
    def test_exact_result_and_explicit_assumption(self):
        draft = bind_analysis_draft(payload(), (PAGE,))
        self.assertEqual(draft.evaluation.alternatives[0].score, Fraction(3, 10))
        self.assertEqual(draft.bases[0].sources[0].extract(PAGE), "12")
        self.assertEqual(draft.bases[1].sources, ())
        self.assertEqual(draft.gaps, ("Kalite ölçümü eksik",))

    def test_fabricated_and_unavailable_evidence_rejected(self):
        raw = payload()
        raw["alternatives"][0]["scores"][0]["sources"][0]["quote"] = "13"
        with self.assertRaises(ValueError):
            bind_analysis_draft(raw, (PAGE,))
        with self.assertRaises(ValueError):
            bind_analysis_draft(payload(), ())

    def test_no_model_supplied_totals_or_missing_criterion(self):
        raw = payload()
        raw["alternatives"][0]["total"] = 1
        with self.assertRaises(ValueError):
            bind_analysis_draft(raw, (PAGE,))
        raw = payload()
        raw["alternatives"][0]["scores"].pop()
        with self.assertRaises(ValueError):
            bind_analysis_draft(raw, (PAGE,))

    def test_duplicate_evidence_and_unsupported_score_rejected(self):
        raw = payload()
        score = raw["alternatives"][0]["scores"][0]
        score["sources"] *= 2
        with self.assertRaises(ValueError):
            bind_analysis_draft(raw, (PAGE,))
        raw = payload()
        raw["alternatives"][0]["scores"][0]["value"] = True
        with self.assertRaises(ValueError):
            bind_analysis_draft(raw, (PAGE,))

    def test_render_exposes_exact_calculation_assumptions_and_sources(self):
        draft = bind_analysis_draft(payload(), (PAGE,))
        output = render_analysis_draft(draft, (PAGE,))
        for part in ('Kesin hesaplanan puan: 3/10', 'Ağırlık: 2', 'Ölçek varsayımı:',
                     'Kaynaklı model yorumu: "Ölçülen fiyatın yorumu"',
                     'Kaynaksız varsayım: "Henüz ölçülmedi"', 'Kaynak alıntısı: "12"',
                     PAGE.url, 'Eksik bilgi: "Kalite ölçümü eksik"', 'henüz doğrulanmadı'):
            self.assertIn(part, output)

    def test_render_rejects_tampered_score_or_missing_basis(self):
        draft = bind_analysis_draft(payload(), (PAGE,))
        row = draft.evaluation.alternatives[0]
        altered = replace(draft.evaluation, alternatives=(replace(row, score=Fraction(9, 10)),))
        for candidate in (replace(draft, evaluation=altered), replace(draft, bases=draft.bases[:1]),
                          replace(draft, bases=draft.bases + draft.bases[:1])):
            with self.assertRaises(ValueError):
                render_analysis_draft(candidate, (PAGE,))

    def test_render_rejects_missing_source_and_preserves_ties(self):
        raw = payload()
        raw["alternatives"].append(raw["alternatives"][0] | {"name": "B"})
        draft = bind_analysis_draft(raw, (PAGE,))
        with self.assertRaises(ValueError):
            render_analysis_draft(draft, ())
        output = render_analysis_draft(draft, (PAGE,))
        self.assertEqual(output.count("Kesin hesaplanan puan: 3/10"), 2)
        self.assertLess(output.index('Alternatif: "A"'), output.index('Alternatif: "B"'))
