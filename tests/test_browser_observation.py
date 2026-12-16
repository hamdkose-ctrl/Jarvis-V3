import unittest
from dataclasses import replace

from jarvis.browser_observation import (DocumentState, VideoState, observe_document,
                                        observe_public_region, observe_public_links, observe_video, navigate)
from jarvis.web_evidence import bind_excerpt


class Session:
    def __init__(self, *, after=None, url="https://example.invalid/watch#one", count=1):
        self.frame = {"id": "frame", "loaderId": "loader", "url": "https://example.invalid/watch", "urlFragment": "#one"}
        self.after = after or self.frame
        self.reads = 0
        self.calls = []
        self.value = {"url": url, "ready": "complete", "count": count,
                      "media": {"position": 2.5, "duration": None, "paused": False,
                                "ended": False, "ready_state": 4, "has_source": True}}

    def send(self, method, params=None):
        self.calls.append((method, params))
        if method == "Page.getFrameTree":
            self.reads += 1
            return {"frameTree": {"frame": self.frame if self.reads == 1 else self.after}}
        if method == "Page.createIsolatedWorld":
            return {"executionContextId": 7}
        if method == "Runtime.evaluate":
            return {"result": {"value": self.value}}
        raise AssertionError(method)


class BrowserObservationTests(unittest.TestCase):
    def test_document_url_includes_fragment_and_isolated_world_used(self):
        session = Session()
        result = observe_document(session)
        self.assertEqual(result, DocumentState("frame", "loader", session.value["url"], "complete"))
        self.assertEqual(session.calls[1][1]["frameId"], "frame")
        self.assertEqual(session.calls[2][1]["contextId"], 7)

    def test_same_url_new_document_and_changed_fragment_are_rejected(self):
        for changes in ({"loaderId": "new"}, {"id": "new"}, {"urlFragment": "#two"}):
            after = Session().frame | changes
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                observe_document(Session(after=after))
        with self.assertRaises(ValueError):
            observe_video(Session(url="https://example.invalid/other"))

    def test_single_video_observes_unknown_duration(self):
        state = observe_video(Session())
        self.assertEqual(state.position, 2.5)
        self.assertIsNone(state.duration)
        self.assertFalse(state.paused)
        self.assertTrue(state.has_source)
        for count in (0, 2, True):
            with self.subTest(count=count), self.assertRaises(ValueError):
                observe_video(Session(count=count))

    def test_invalid_native_media_shape_fails_closed(self):
        valid = observe_video(Session())
        for changes in ({"position": True}, {"duration": float("inf")}, {"position": -1},
                        {"paused": 1}, {"ready_state": 5}, {"has_source": None}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(valid, **changes)

    def test_document_and_media_repr_hide_url_and_frame_identity(self):
        state = observe_video(Session(url="https://example.invalid/watch#one"))
        self.assertNotIn(state.document.url, repr(state.document))
        self.assertNotIn(state.document.url, repr(state))
        self.assertNotIn("loader", repr(state.document))


    def test_public_region_binds_actual_text_to_document(self):
        session = Session()
        session.value.update(readable=True, text="Yayın: 2026-12-15")
        expected = DocumentState("frame", "loader", session.value["url"], "complete")
        observation = observe_public_region(session, expected=expected, region="article", max_chars=100)
        self.assertEqual(observation.url, expected.url)
        self.assertEqual(observation.document_id, '["frame","loader"]')
        self.assertEqual(bind_excerpt(observation, 7, 17, "2026-12-15").extract(observation), "2026-12-15")

    def test_public_region_stale_document_rejected_before_native_read(self):
        session = Session()
        expected = DocumentState("frame", "old", session.value["url"], "complete")
        with self.assertRaises(ValueError):
            observe_public_region(session, expected=expected, region="main", max_chars=100)
        self.assertEqual([method for method, _ in session.calls], ["Page.getFrameTree"])

    def test_public_region_unavailable_or_oversized_never_returns_partial(self):
        for value in ({"readable": False}, {"readable": True, "text": "12345"},
                      {"readable": True, "text": " "}, {"readable": True, "text": 1}):
            session = Session()
            session.value.update(value)
            expected = DocumentState("frame", "loader", session.value["url"], "complete")
            with self.subTest(value=value), self.assertRaises(ValueError):
                observe_public_region(session, expected=expected, region="main", max_chars=4)

    def test_public_region_rejects_unsupported_scope_and_nonweb_before_read(self):
        session = Session()
        expected = DocumentState("frame", "loader", session.value["url"], "complete")
        for document, region, limit in ((expected, "body", 100), (expected, "main", True),
                                        (expected, "main", 100_001),
                                        (replace(expected, url="file:///private"), "main", 100)):
            with self.subTest(region=region, limit=limit), self.assertRaises(ValueError):
                observe_public_region(session, expected=document, region=region, max_chars=limit)
        self.assertEqual(session.calls, [])


    def test_public_links_return_candidates_and_explicit_omissions(self):
        session = Session()
        session.value.update(links=[{"label": "Haberler", "url": "https://example.invalid/news"}], omitted=2)
        expected = DocumentState("frame", "loader", session.value["url"], "complete")
        result = observe_public_links(session, expected=expected, region="main", max_links=1)
        self.assertEqual(result.document, expected)
        self.assertEqual([(link.label, link.url) for link in result.links],
                         [("Haberler", "https://example.invalid/news")])
        self.assertEqual(result.omitted, 2)
        self.assertEqual((result.region, result.max_links), ("main", 1))
        self.assertNotIn("Haberler", repr(result))
        self.assertNotIn("https://example.invalid/news", repr(result.links[0]))

    def test_public_links_distinguish_empty_and_unavailable(self):
        session = Session()
        expected = DocumentState("frame", "loader", session.value["url"], "complete")
        with self.assertRaises(ValueError):
            observe_public_links(session, expected=expected, region="main", max_links=10)
        session = Session()
        session.value.update(links=[], omitted=0)
        result = observe_public_links(session, expected=expected, region="main", max_links=10)
        self.assertEqual(result.links, ())
        self.assertEqual(result.omitted, 0)

    def test_public_links_reject_malformed_native_results(self):
        link = {"label": "Read", "url": "https://example.invalid/article"}
        for links, omitted in (([link, link], 0), ([link], True), ([link], -1),
                               ([link | {"extra": 1}], 0), ([link | {"label": " "}], 0),
                               ([link | {"url": "javascript:alert(1)"}], 0),
                               ([link | {"url": "https://user:pass@example.invalid/"}], 0)):
            session = Session()
            session.value.update(links=links, omitted=omitted)
            expected = DocumentState("frame", "loader", session.value["url"], "complete")
            with self.subTest(links=links, omitted=omitted), self.assertRaises(ValueError):
                observe_public_links(session, expected=expected, region="article", max_links=1)

    def test_public_links_never_reads_stale_or_unsupported_scope(self):
        session = Session()
        expected = DocumentState("frame", "loader", session.value["url"], "complete")
        for document, region, limit in ((expected, "body", 10), (expected, "main", True),
                                        (expected, "main", 101),
                                        (replace(expected, url="file:///private"), "main", 10)):
            with self.subTest(region=region, limit=limit), self.assertRaises(ValueError):
                observe_public_links(session, expected=document, region=region, max_links=limit)
        self.assertEqual(session.calls, [])
        with self.assertRaises(ValueError):
            observe_public_links(session, expected=replace(expected, loader_id="old"),
                                       region="main", max_links=10)
        self.assertEqual([method for method, _ in session.calls], ["Page.getFrameTree"])


class NavigationSession(Session):
    def __init__(self, *, destination="https://example.invalid/news", response=None, actual=None):
        super().__init__()
        self.destination = destination
        self.response = response if response is not None else {"frameId": "frame", "loaderId": "new"}
        self.actual = actual if actual is not None else {"id": "frame", "loaderId": "new", "url": destination}

    def send(self, method, params=None):
        if method == "Page.navigate":
            self.calls.append((method, params))
            if isinstance(self.response, Exception):
                raise self.response
            self.frame = self.after = self.actual
            self.value = {"url": self.actual["url"] + self.actual.get("urlFragment", ""), "ready": "complete"}
            return self.response
        return super().send(method, params)


class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.expected = DocumentState("frame", "loader", "https://example.invalid/watch#one", "complete")

    def test_admission_precedes_single_native_dispatch_and_live_result(self):
        session = NavigationSession()
        def admit(target):
            self.assertNotIn("Page.navigate", [method for method, _ in session.calls])
            self.assertIn(session.destination, target)
            session.calls.append(("admit", target))
            return True
        actual = navigate(session, expected=self.expected, destination=session.destination, admit=admit, wait_s=0)
        self.assertEqual(actual, DocumentState("frame", "new", session.destination, "complete"))
        calls = [method for method, _ in session.calls]
        self.assertEqual(calls.count("Page.navigate"), 1)
        self.assertEqual(calls[calls.index("admit") + 1], "Page.navigate")
        self.assertEqual(session.calls[calls.index("Page.navigate")][1],
                         {"url": session.destination, "frameId": "frame"})

    def test_stale_scope_and_denied_admission_never_dispatch(self):
        for expected, allow in ((replace(self.expected, loader_id="old"), True),
                                (self.expected, False), (self.expected, 1)):
            session = NavigationSession()
            with self.subTest(expected=expected, allow=allow), self.assertRaises(ValueError):
                navigate(session, expected=expected, destination=session.destination, admit=lambda _: allow)
            self.assertNotIn("Page.navigate", [method for method, _ in session.calls])

    def test_nonweb_destination_is_refused_before_any_command(self):
        session = NavigationSession()
        for dest in ("file:///secret", "https://u:p@example.invalid/", "javascript:alert(1)"):
            with self.subTest(dest=dest), self.assertRaises(ValueError):
                navigate(session, expected=self.expected, destination=dest, admit=lambda _: True)
        self.assertEqual(session.calls, [])

    def test_mismatched_loader_redirect_download_and_transport_are_unknown(self):
        for kwargs in ({"actual": {"id": "frame", "loaderId": "other", "url": "https://example.invalid/news"}},
                       {"actual": {"id": "frame", "loaderId": "new", "url": "https://other.invalid/"}},
                       {"response": {"frameId": "frame", "loaderId": "new", "isDownload": True}},
                       {"response": {"frameId": "frame", "errorText": "net::ERR_FAILED"}},
                       {"response": OSError("connection lost")}):
            session = NavigationSession(**kwargs)
            with self.subTest(kwargs=kwargs):
                self.assertIsNone(navigate(session, expected=self.expected, destination=session.destination,
                                           admit=lambda _: True, wait_s=0))
                self.assertEqual([method for method, _ in session.calls].count("Page.navigate"), 1)

    def test_same_document_fragment_is_not_confused_with_reload(self):
        destination = "https://example.invalid/watch#two"
        session = NavigationSession(destination=destination, response={"frameId": "frame"},
                                    actual={"id": "frame", "loaderId": "loader",
                                            "url": "https://example.invalid/watch", "urlFragment": "#two"})
        result = navigate(session, expected=self.expected, destination=destination, admit=lambda _: True, wait_s=0)
        self.assertEqual(result, DocumentState("frame", "loader", destination, "complete"))
        session = NavigationSession(destination=self.expected.url, response={"frameId": "frame"})
        self.assertIsNone(navigate(session, expected=self.expected, destination=self.expected.url,
                                   admit=lambda _: True, wait_s=0))


if __name__ == "__main__":
    unittest.main()
