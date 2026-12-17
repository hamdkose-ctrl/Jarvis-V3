import unittest
from urllib.parse import parse_qs, urlsplit

from jarvis.browser_observation import DocumentState, LinkCandidate, PublicLinks
from jarvis.web_targets import (SearchService, search_destination, selected_destination,
                                selected_youtube_video, youtube_video_id, youtube_watch_destination,
                                navigate_search, navigate_selected_result)


VIDEO = "AbCdEf12_-3"
OTHER = "12345678901"
WATCH = "https://www.youtube.com/watch?v=" + VIDEO


def links(*candidates):
    return PublicLinks(DocumentState("frame", "loader", "https://example.invalid/", "complete"),
                       candidates, 0, "main", 10)


class WebTargetTests(unittest.TestCase):
    def test_explicit_service_and_unicode_query_encoding(self):
        query = "İstanbul & hava=kar #1"
        for service, host, key in ((SearchService.GOOGLE, "www.google.com", "q"),
                                   (SearchService.YOUTUBE, "www.youtube.com", "search_query")):
            with self.subTest(service=service):
                parsed = urlsplit(search_destination(service, query))
                self.assertEqual(parsed.hostname, host)
                self.assertEqual(parse_qs(parsed.query), {key: [query]})
                self.assertEqual(parsed.fragment, "")
        for service, query in (("google", "x"), (SearchService.GOOGLE, " "),
                               (SearchService.YOUTUBE, "x" * 501), (SearchService.GOOGLE, "x\ny")):
            with self.subTest(service=service, query=query), self.assertRaises(ValueError):
                search_destination(service, query)

    def test_selected_link_is_exact_and_not_label_only(self):
        first = LinkCandidate("Haber", "https://example.invalid/one")
        second = LinkCandidate("Haber", "https://example.invalid/two")
        observed = links(first, second)
        self.assertEqual(selected_destination(observed, second), second.url)
        with self.assertRaises(ValueError):
            selected_destination(observed, LinkCandidate("Haber", "https://example.invalid/three"))
        with self.assertRaises(ValueError):
            selected_destination(observed, LinkCandidate("Changed", second.url))

    def test_supported_video_links_and_canonical_single_video(self):
        for url in (WATCH, WATCH + "&list=abc&t=20", "https://m.youtube.com/watch?v=" + VIDEO,
                    "https://youtu.be/" + VIDEO + "?si=abc"):
            with self.subTest(url=url):
                self.assertEqual(youtube_video_id(url), VIDEO)
        self.assertEqual(youtube_watch_destination(VIDEO), WATCH)

    def test_rejects_host_spoofing_routes_and_ambiguous_identifiers(self):
        invalid = ("http://www.youtube.com/watch?v=" + VIDEO,
                   "https://www.youtube.com.evil.invalid/watch?v=" + VIDEO,
                   "https://evil.invalid@www.youtube.com/watch?v=" + VIDEO,
                   "https://www.youtube.com:444/watch?v=" + VIDEO,
                   "https://www.youtube.com/redirect?v=" + VIDEO,
                   "https://www.youtube.com/shorts/" + VIDEO,
                   WATCH + "&v=" + OTHER, WATCH + "&%76=" + VIDEO,
                   "https://www.youtube.com/watch?v=", "https://youtu.be/" + VIDEO + "/more",
                   "https://youtu.be/" + VIDEO + "?v=" + OTHER,
                   "https://youtu.be/" + VIDEO + "%2F", "https://www.youtube.com/watch?v=１２３４５６７８９０１")
        for url in invalid:
            with self.subTest(url=url), self.assertRaises(ValueError):
                youtube_video_id(url)
        for video_id in (True, "x", "abcdefghij/", "abcdefghijé"):
            with self.subTest(video_id=video_id), self.assertRaises(ValueError):
                youtube_watch_destination(video_id)

    def test_selected_video_cannot_substitute_unobserved_id(self):
        a = LinkCandidate("Video", WATCH)
        b = LinkCandidate("Video", youtube_watch_destination(OTHER))
        self.assertEqual(selected_youtube_video(links(a), a), VIDEO)
        with self.assertRaises(ValueError):
            selected_youtube_video(links(a), b)
        unrelated = LinkCandidate("Video", "https://example.invalid/video")
        with self.assertRaises(ValueError):
            selected_youtube_video(links(unrelated), unrelated)


    def test_search_uses_existing_navigation_and_exact_encoded_query(self):
        from unittest.mock import patch
        expected = links().document
        admission = lambda _: False
        query = "İstanbul & hava"
        with patch("jarvis.web_targets.navigate", return_value=None) as navigation:
            self.assertIsNone(navigate_search(object(), expected=expected, service=SearchService.GOOGLE,
                                              query=query, admit=admission, wait_s=0))
            navigation.assert_called_once()
            self.assertEqual(navigation.call_args.kwargs, {
                "expected": expected, "destination": search_destination(SearchService.GOOGLE, query),
                "admit": admission, "wait_s": 0})

    def test_selected_result_rechecks_original_region_and_bound(self):
        from unittest.mock import patch
        from dataclasses import replace
        candidate = LinkCandidate("Haber", "https://example.invalid/one")
        observed = replace(links(candidate), region="article", max_links=1)
        cdp = object()
        admit = lambda _: False
        with patch("jarvis.web_targets.observe_public_links", return_value=observed) as refresh, \
                patch("jarvis.web_targets.navigate", return_value=None) as navigation:
            self.assertIsNone(navigate_selected_result(cdp, observed=observed, candidate=candidate,
                                                       admit=admit, wait_s=0))
            refresh.assert_called_once_with(cdp, expected=observed.document, region="article", max_links=1)
            navigation.assert_called_once_with(cdp, expected=observed.document, destination=candidate.url,
                                               admit=admit, wait_s=0)

    def test_stale_selected_result_never_navigates_or_retargets(self):
        from unittest.mock import patch
        candidate = LinkCandidate("Haber", "https://example.invalid/one")
        observed = links(candidate)
        changed = links(LinkCandidate("Haber", "https://example.invalid/two"))
        for current in (changed, links(LinkCandidate("Değişti", candidate.url)), links()):
            with patch("jarvis.web_targets.observe_public_links", return_value=current), \
                    patch("jarvis.web_targets.navigate") as navigation:
                with self.assertRaises(ValueError):
                    navigate_selected_result(object(), observed=observed, candidate=candidate, admit=lambda _: True)
                navigation.assert_not_called()
        with patch("jarvis.web_targets.observe_public_links") as refresh:
            with self.assertRaises(ValueError):
                navigate_selected_result(object(), observed=observed, candidate=changed.links[0], admit=lambda _: True)
            refresh.assert_not_called()


if __name__ == "__main__":
    unittest.main()
