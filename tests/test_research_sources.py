"""Source research must keep real excerpts, dates and missing results distinct."""
from datetime import datetime, timezone
import unittest

from jarvis.web_evidence import PageObservation


class ResearchSourcesTests(unittest.TestCase):
    def test_exact_topic_is_bound_and_missing_source_is_not_evidence(self):
        from jarvis.research_sources import collect_sources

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
        from jarvis.research_sources import collect_sources, decode_sources, render_sources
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
