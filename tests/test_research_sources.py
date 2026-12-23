"""Source research must keep real excerpts, dates and missing results distinct."""
from datetime import datetime, timezone
import unittest

from jarvis.web.web_evidence import PageObservation


class ResearchSourcesTests(unittest.TestCase):
    def test_exact_topic_is_bound_and_missing_source_is_not_evidence(self):
        from jarvis.web.research_sources import collect_sources

        first = "https://www.iana.org/help/example-domains"
        second = "https://www.rfc-editor.org/rfc/rfc2606.txt"
        actual = "Example Domains\nThe domain example.com is for documentation.\nLast revised 2026-09-27."
        attempted = []

        def read(url):
            attempted.append(url)
            if url == second:
                raise OSError("raw network detail")
            return PageObservation(url, "observed", datetime(2026, 12, 17, tzinfo=timezone.utc), actual)

        rows = collect_sources((first, second), "example.com", read)
        self.assertEqual(attempted, [first, second])
        self.assertEqual(rows[0]["status"], "observed")
        self.assertIn(rows[0]["quote"], actual)
        self.assertIn("example.com", rows[0]["quote"])
        self.assertEqual(rows[0]["dates"], [["updated", "2026-09-27"]])
        self.assertEqual(rows[1], {"url": second, "status": "unreadable"})

    def test_date_roles_and_unrelated_page_cannot_create_false_comparison(self):
        from jarvis.web.research_sources import collect_sources, decode_sources, render_sources
        import json

        first = "https://www.iana.org/help/example-domains"
        second = "https://www.rfc-editor.org/rfc/rfc2606.txt"
        texts = {
            first: "Publication date: 2024-01-10\nEvent date: 2024-08-02\nexample.com is reserved.",
            second: "RFC: 2606             June 1999\nA source about something else.",
        }

        def read(url):
            return PageObservation(url, url, datetime(2026, 12, 17, tzinfo=timezone.utc), texts[url])

        rows = collect_sources((first, second), "example.com", read)
        self.assertEqual(rows[0]["dates"], [["publication", "2024-01-10"], ["event", "2024-08-02"]])
        self.assertEqual(rows[1], {"url": second, "status": "no_match"})
        proof = json.dumps(rows, ensure_ascii=False)
        self.assertIn("1/2", render_sources(proof, (first, second)))
        with self.assertRaises(ValueError):
            decode_sources(proof, (second, first))
        rows[1]["quote"] = "Fabricated corroboration"
        with self.assertRaises(ValueError):
            decode_sources(json.dumps(rows), (first, second))

    def test_observed_reference_does_not_count_as_independent_corroboration(self):
        from jarvis.web.research_sources import collect_sources, render_sources
        import json
        first = "https://www.iana.org/help/example-domains"
        second = "https://www.rfc-editor.org/rfc/rfc2606.txt"
        now = datetime(2026, 12, 17, tzinfo=timezone.utc)
        article = "For documentation use example.com."
        rfc = "\n" * 6 + "Network Working Group\nRequest for Comments: 2606\nBCP: 32    June 1999\nThe domain example.com is reserved."
        for backref, expected in (
            ("https://www.iana.org/go/rfc2606", "reference"),
            (second, "reference"),
            ("https://www.iana.org/go/rfc6761", None),
            (second + "?redirect=1", None),
        ):
            with self.subTest(backref=backref):
                docs = {
                    first: PageObservation(first, "a", now, article, links=(backref,)),
                    second: PageObservation(second, "b", now, rfc),
                }
                rows = collect_sources((first, second), "example.com", docs.__getitem__)
                self.assertEqual(rows[0].get("relation"), expected)
                self.assertEqual(rows[1]["dates"], [["publication", "June 1999"]])
                if expected:
                    self.assertIn("olarak say", render_sources(json.dumps(rows), (first, second)))
        wrong = PageObservation(second, "c", now, rfc.replace("Comments: 2606", "Comments: 6761"))
        docs[first] = PageObservation(first, "a", now, article, links=("https://www.iana.org/go/rfc2606",))
        docs[second] = wrong
        self.assertNotIn("relation", collect_sources((first, second), "example.com", docs.__getitem__)[0])

    def test_same_host_and_republished_text_are_not_independent_proof(self):
        from jarvis.web.research_sources import collect_sources
        first = "https://p.example/a"
        now = datetime(2026, 12, 17, tzinfo=timezone.utc)
        for second, other, expected in (
            ("https://p.example/b", "Report says 24.", "same_host"),
            ("https://q.example/b", "Report says  20.", "same_text"),
            ("https://q.example/b", "Report says 24.", None),
        ):
            with self.subTest(second=second, other=other):
                docs = {
                    first: PageObservation(first, "a", now, "Report says 20."),
                    second: PageObservation(second, "b", now, other),
                }
                rows = collect_sources((first, second), "report", docs.__getitem__)
                self.assertEqual(rows[0].get("relation"), expected)

    def test_exact_dated_values_disagree_only_on_same_record(self):
        from jarvis.web.research_sources import collect_sources, render_sources
        import json
        urls = ("https://example.com/report", "https://example.org/report")
        now = datetime(2026, 12, 17, tzinfo=timezone.utc)
        samples = (
            ("2026-12-17T12:00:00Z | Cedar Bridge traffic | 20 vehicles",
             "2026-12-17T12:00:00Z | Cedar Bridge traffic | 40 vehicles", True),
            ("2026-12-17T12:00:00Z | Cedar Bridge traffic | 20 vehicles",
             "2026-12-18T12:00:00Z | Cedar Bridge traffic | 40 vehicles", False),
            ("2026-12-17T12:00:00Z | Cedar Bridge traffic | 20 vehicles",
             "2026-12-17T12:00:00Z | Cedar Bridge traffic | 40 persons", False),
            ("2026-12-17T12:00:00Z | Cedar Bridge traffic | 20 vehicles",
             "2026-12-17T12:00:00Z | Cedar Bridge traffic | 20.0 vehicles", False),
            ("2026-12-17T12:00:00Z | Cedar Bridge traffic | true",
             "2026-12-17T12:00:00Z | Cedar Bridge traffic | false", True),
            ("2026-12-17T12:00:00Z | Cedar Bridge traffic | true",
             "2026-12-17T12:00:00Z | Cedar Bridge traffic | false\n2026-12-17T12:00:00Z | Cedar Bridge traffic | true", False),
            ("2026-12-17T12:00:00Z | Cedar Bridge traffic | true",
             "2026-12-17T12:00:00Z | Cedar Bridge traffic estimate | false", False),
            ("Cedar Bridge traffic is open.", "Cedar Bridge traffic is closed.", False),
            ("2026-02-30T12:00:00Z | Cedar Bridge traffic | true",
             "2026-02-30T12:00:00Z | Cedar Bridge traffic | false", False),
        )
        for left, right, conflict in samples:
            with self.subTest(left=left, right=right):
                fixtures = dict(zip(urls, (left, right), strict=True))
                def read(url):
                    return PageObservation(url, url, now, fixtures[url])
                rows = collect_sources(urls, "Cedar Bridge traffic", read)
                rendered = render_sources(json.dumps(rows), urls)
                self.assertEqual("kaynaklar farkl" in rendered.lower(), conflict)
                if conflict:
                    self.assertEqual(rows[0]["quote"], left)
                    self.assertEqual(rows[1]["quote"], right)
                    self.assertIn("ba\u011f\u0131ms\u0131zl\u0131\u011f\u0131 do\u011frulanmad\u0131", rendered)

    def test_rfc_update_uses_only_matching_verified_header_in_both_orders(self):
        from jarvis.web.research_sources import collect_sources, render_sources
        import json
        old = "https://www.rfc-editor.org/rfc/rfc2606.txt"
        new = "https://www.rfc-editor.org/rfc/rfc6761.txt"
        time = datetime(2026, 12, 17, tzinfo=timezone.utc)
        old_text = "\n\nNetwork Working Group\nRequest for Comments: 2606\nexample.com"
        for header, body, expected in (
            ("Updates: 1918, 2606 (if approved)", "", "same_host"),
            ("Updates: 1918, 2606", "", "updates"),
            ("Updates: 1918, 26060", "", "same_host"),
            ("", "\n\nUpdates: 2606", "same_host"),
        ):
            for urls in ((old, new), (new, old)):
                with self.subTest(header=header, body=body, urls=urls):
                    new_text = ("\n\nInternet Engineering Task Force (IETF)\nRequest for Comments: 6761\n"
                                + header + "               Apple Inc.\nCategory: Standards Track               February 2013"
                                + "\n\nSpecial-Use Domain Names\nexample.com" + body)
                    docs = dict(zip((old, new),(old_text, new_text),strict=True))
                    def read(url):
                        return PageObservation(url, url, time, docs[url])
                    rows = collect_sources(urls, "example.com", read)
                    self.assertEqual(rows[0]["relation"], expected)
                    if expected == "updates":
                        self.assertIn("g\u00fcncelliyor", render_sources(json.dumps(rows), urls))

    def test_topic_uses_explicit_alias_assignment_without_guessing_unbound_values(self):
        from jarvis.web.research_sources import collect_sources
        urls = ("https://example.com/paper", "https://example.org/paper")
        now = datetime(2026, 12, 17, tzinfo=timezone.utc)
        topic = "growth rate"
        for text, expected in (
            ("A1=88 before the definition. We discuss the growth rate (A1). The introduction spends many words explaining why the earlier survey design did not study this effect. "
             "Another reading B1=18. Our baseline is A1=7.25 percent. "
             "A sensitivity run gives A1=7.5 percent.", "A1=7.25"),
            ("We discuss the growth rate. Another reading is A1=88 percent.", "growth rate"),
            ("We discuss the growth rate (A1). Other results use XA1=88 percent.", "growth rate"),
            ("We discuss the growth rate (A1). It is also called growth rate (B1). "
             "Our baseline B1=88 percent.", "growth rate"),
            ("We discuss the growth rate (A1). Another topic is A1 long after the introduction.", "growth rate"),
        ):
            with self.subTest(text=text):
                def read(url):
                    return PageObservation(url, url, now, text)
                rows = collect_sources(urls, topic, read)
                quote = rows[0]["quote"]
                self.assertIn(expected, quote)
                self.assertIn(quote, text)
                self.assertLessEqual(len(quote.split()), 20)
                if expected == "A1=7.25":
                    self.assertNotIn("A1=88", quote)
                    self.assertIn("baseline", quote)

    def test_reported_estimates_are_not_definite_contradictions(self):
        from jarvis.web.research_sources import collect_sources, render_sources
        import json
        urls = ("https://example.com/team-a", "https://example.org/team-b")
        now = datetime(2026, 12, 17, tzinfo=timezone.utc)
        left = r"Result: expansion rate $H_0 = (67.4\pm 0.5)$km/s/Mpc."
        for right, expected in (
            ("Result: expansion rate H0=73.04+-1.04 km/s/Mpc.", True),
            ("Result: expansion rate H0=67.40+-1.04 km/s/Mpc.", False),
            ("Result: expansion rate H0=73.04+-1.04 m/s/Mpc.", False),
            ("Result: expansion rate B0=73.04+-1.04 km/s/Mpc.", False),
            ("Result: expansion rate H0=73.04 km/s/Mpc.", False),
            ("Result: expansion rate H0=73.04+-1.04 km/s/Mpc; H0=74+-1 km/s/Mpc.", False),
        ):
            with self.subTest(right=right):
                text = dict(zip(urls, (left, right)))
                def read(url):
                    return PageObservation(url, url, now, text[url])
                rows = collect_sources(urls, "expansion rate", read)
                proof = render_sources(json.dumps(rows), urls)
                self.assertEqual(rows[0].get("comparison"), "different_estimates" if expected else None)
                self.assertNotIn("kaynaklar farkl", proof.lower())
                if expected:
                    self.assertIn("Tahminler ayn\u0131 birimde farkl\u0131", proof)
                    self.assertIn("kesin \u00e7eli\u015fki", proof)
                    self.assertIn("67.4", proof)
                    self.assertIn("73.04", proof)

    def test_estimates_keep_separate_literal_abstract_context(self):
        from jarvis.web.research_sources import collect_sources, render_sources
        import json
        urls = ("https://example.com/paper-a", "https://example.org/paper-b")
        now = datetime(2026, 12, 17, tzinfo=timezone.utc)
        intro_a = "We measured the red sensor using optical observations."
        intro_b = "We measured the red sensor using thermal observations."
        boilerplate = "Our sample excluded the earlier records and we retained full data for separate validation. "
        texts = (
            "Abstract:" + intro_a + " " + boilerplate + "Result: growth rate R0=7+-1 percent.",
            "Abstract: " + intro_b + " " + boilerplate + "Result: growth rate R0=9+-1 percent.",
        )
        def read(url):
            return PageObservation(url, url, now, texts[urls.index(url)])
        rows = collect_sources(urls, "growth rate", read)
        self.assertEqual(rows[0]["comparison"], "different_estimates")
        self.assertEqual([r.get("abstract_context") for r in rows], [intro_a, intro_b])
        report = render_sources(json.dumps(rows), urls)
        self.assertIn(intro_a, report)
        self.assertIn(intro_b, report)
        self.assertIn("Y\u00f6ntem ve belirsizlik", report)
        rows[1]["abstract_context"] = "a" * 321
        with self.assertRaises(ValueError):
            render_sources(json.dumps(rows), urls)

    def test_unlabeled_or_multiline_introduction_is_not_abstract_context(self):
        from jarvis.web.research_sources import collect_sources
        urls = ("https://example.com/paper-a", "https://example.org/paper-b")
        now = datetime(2026, 12, 17, tzinfo=timezone.utc)
        texts = (
            "Advertisement. Abstract: We say nothing about the instruments. Result: growth rate R0=7+-1 percent.",
            "Abstract: Intro title\nNew subsection. Result: growth rate R0=9+-1 percent.",
        )
        def read(url):
            return PageObservation(url, url, now, texts[urls.index(url)])
        rows = collect_sources(urls, "growth rate", read)
        self.assertEqual(rows[0]["comparison"], "different_estimates")
        self.assertNotIn("abstract_context", rows[0])
        self.assertNotIn("abstract_context", rows[1])

    def test_archive_submission_is_not_publication_or_truth(self):
        from jarvis.web.research_sources import collect_sources, decode_sources, render_sources
        import json
        archive = "https://arxiv.org/abs/1807.06209"
        other = "https://example.org/abs/2112.04510"
        now = datetime(2026, 12, 17, tzinfo=timezone.utc)
        metadata = "[Submitted on 17 Jul 2018 (v1), last revised 9 Aug 2021 (this version, v4)]"
        def read(url):
            return PageObservation(url, url, now, "Hubble constant appears in the abstract.", dateline=metadata)
        rows = collect_sources((archive, other), "Hubble constant", read)
        self.assertEqual(rows[0]["dates"], [["submitted", "2018-07-17"], ["archive_revision", "2021-08-09"]])
        self.assertEqual(rows[1]["dates"], [])
        report = render_sources(json.dumps(rows), (archive, other))
        self.assertIn("Hakem incelemesi", report)
        self.assertNotIn("Yay\u0131n tarihi (kaynakta): 2018-07-17", report)
        self.assertIn("Kaynak iddialar\u0131n\u0131n do\u011frulu\u011fu ayr\u0131ca do\u011frulanmad\u0131.", report)
        rows[1]["dates"] = [["submitted", "2018-07-17"]]
        with self.assertRaises(ValueError):
            decode_sources(json.dumps(rows), (archive, other))
