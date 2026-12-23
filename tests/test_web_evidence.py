import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from jarvis.web.web_evidence import PageObservation, SourceSpan, bind_excerpt


NOW = datetime(2026, 12, 16, tzinfo=timezone.utc)
TEXT = "📰 Yayın: 2026-12-15\nOlay: 2026-12-14\nKaynak: ölçüm."


def page(**changes):
    values = dict(url="https://example.invalid/report", document_id="doc-1",
                  observed_at=NOW, text=TEXT)
    return PageObservation(**(values | changes))


def bind(observation, quote):
    start = observation.text.index(quote)
    return bind_excerpt(observation, start, start + len(quote), quote)


class WebEvidenceTests(unittest.TestCase):
    def test_exact_unicode_offsets_keep_event_and_publication_quotes_separate(self):
        observation = page()
        published = bind(observation, "Yayın: 2026-12-15")
        event = bind(observation, "Olay: 2026-12-14")
        self.assertEqual(published.extract(observation), "Yayın: 2026-12-15")
        self.assertEqual(event.extract(observation), "Olay: 2026-12-14")
        self.assertNotEqual(published.start, event.start)
        self.assertEqual(published.extract(page()), published.extract(observation))

    def test_changed_content_at_same_url_and_document_rejects_old_span(self):
        observation = page()
        span = bind(observation, "Yayın: 2026-12-15")
        changed = replace(observation, text=TEXT + " Yeni bilgi.")
        self.assertNotEqual(observation.fingerprint, changed.fingerprint)
        with self.assertRaises(ValueError):
            span.extract(changed)
        self.assertEqual(span.extract(observation), "Yayın: 2026-12-15")

    def test_same_content_on_different_observations_not_interchangeable(self):
        observation = page()
        span = bind(observation, "ölçüm")
        for other in (page(url=observation.url + "#section"), page(document_id="doc-2"),
                      page(observed_at=NOW + timedelta(seconds=1))):
            with self.subTest(other=other), self.assertRaises(ValueError):
                span.extract(other)

    def test_no_retargeting_to_matching_text_elsewhere(self):
        observation = page(text="2026-12-15 / 2026-12-14 / 2026-12-15")
        first = bind(observation, "2026-12-15")
        last = bind_excerpt(observation, 26, 36, "2026-12-15")
        self.assertNotEqual(first, last)
        with self.assertRaises(ValueError):
            bind_excerpt(observation, 13, 23, "2026-12-15")

    def test_rejects_fabrication_case_change_and_out_of_bounds(self):
        observation = page()
        start = TEXT.index("ölçüm")
        for end, quote in ((start + 5, "ÖLÇÜM"), (start + 5, "başka"),
                           (len(TEXT) + 1, TEXT[start:])):
            with self.subTest(end=end, quote=quote), self.assertRaises(ValueError):
                bind_excerpt(observation, start, end, quote)
        for start, end in ((-1, 1), (0, 0), (5, 2), (True, 2), (0, 1.0)):
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                SourceSpan(observation.fingerprint, start, end)
        with self.assertRaises(ValueError):
            bind_excerpt(page(text="a b"), 1, 2, " ")
        with self.assertRaises(ValueError):
            SourceSpan("wrong", 0, 1)

    def test_invalid_urls_and_empty_observation_rejected(self):
        for url in ("file:///report", "javascript:alert(1)", "https://", "https://u:p@example.invalid/",
                    "https://u@example.invalid/", "https://example.invalid:99999/", "https://example.invalid:0/",
                    " https://example.invalid/", "https://exa\nmple.invalid/", "https://example.invalid\\x"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                page(url=url)
        for changes in ({"text": " "}, {"document_id": ""}, {"observed_at": NOW.replace(tzinfo=None)},
                        {"observed_at": NOW.astimezone(timezone(timedelta(hours=3)))}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                page(**changes)

    def test_repr_does_not_include_source_content_or_url(self):
        observation = page(url="https://example.invalid/PRIVATE_URL", text="PRIVATE_TEXT", document_id="PRIVATE_DOC")
        span = bind(observation, "PRIVATE_TEXT")
        for secret in ("PRIVATE_URL", "PRIVATE_TEXT", "PRIVATE_DOC", observation.fingerprint):
            self.assertNotIn(secret, repr(observation))
            self.assertNotIn(secret, repr(span))


if __name__ == "__main__":
    unittest.main()
