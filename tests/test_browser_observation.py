import unittest
from dataclasses import replace

from jarvis.browser_observation import (DocumentState, VideoState, observe_document,
                                        observe_public_region, observe_public_links, observe_video)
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

    async def send(self, method, params=None):
        self.calls.append((method, params))
        if method == "Page.getFrameTree":
            self.reads += 1
            return {"frameTree": {"frame": self.frame if self.reads == 1 else self.after}}
        if method == "Page.createIsolatedWorld":
            return {"executionContextId": 7}
        if method == "Runtime.evaluate":
            return {"result": {"value": self.value}}
        raise AssertionError(method)


class BrowserObservationTests(unittest.IsolatedAsyncioTestCase):
    async def test_document_url_includes_fragment_and_isolated_world_used(self):
        session = Session()
        result = await observe_document(session)
        self.assertEqual(result, DocumentState("frame", "loader", session.value["url"], "complete"))
        self.assertEqual(session.calls[1][1]["frameId"], "frame")
        self.assertEqual(session.calls[2][1]["contextId"], 7)

    async def test_same_url_new_document_and_changed_fragment_are_rejected(self):
        for changes in ({"loaderId": "new"}, {"id": "new"}, {"urlFragment": "#two"}):
            after = Session().frame | changes
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                await observe_document(Session(after=after))
        with self.assertRaises(ValueError):
            await observe_video(Session(url="https://example.invalid/other"))

    async def test_single_video_observes_unknown_duration(self):
        state = await observe_video(Session())
        self.assertEqual(state.position, 2.5)
        self.assertIsNone(state.duration)
        self.assertFalse(state.paused)
        self.assertTrue(state.has_source)
        for count in (0, 2, True):
            with self.subTest(count=count), self.assertRaises(ValueError):
                await observe_video(Session(count=count))

    async def test_invalid_native_media_shape_fails_closed(self):
        valid = await observe_video(Session())
        for changes in ({"position": True}, {"duration": float("inf")}, {"position": -1},
                        {"paused": 1}, {"ready_state": 5}, {"has_source": None}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(valid, **changes)

    async def test_document_and_media_repr_hide_url_and_frame_identity(self):
        state = await observe_video(Session(url="https://example.invalid/watch#one"))
        self.assertNotIn(state.document.url, repr(state.document))
        self.assertNotIn(state.document.url, repr(state))
        self.assertNotIn("loader", repr(state.document))


    async def test_public_region_binds_actual_text_to_document(self):
        session = Session()
        session.value.update(readable=True, text="Yayın: 2026-12-15")
        expected = DocumentState("frame", "loader", session.value["url"], "complete")
        observation = await observe_public_region(session, expected=expected, region="article", max_chars=100)
        self.assertEqual(observation.url, expected.url)
        self.assertEqual(observation.document_id, '["frame","loader"]')
        self.assertEqual(bind_excerpt(observation, 7, 17, "2026-12-15").extract(observation), "2026-12-15")

    async def test_public_region_stale_document_rejected_before_native_read(self):
        session = Session()
        expected = DocumentState("frame", "old", session.value["url"], "complete")
        with self.assertRaises(ValueError):
            await observe_public_region(session, expected=expected, region="main", max_chars=100)
        self.assertEqual([method for method, _ in session.calls], ["Page.getFrameTree"])

    async def test_public_region_unavailable_or_oversized_never_returns_partial(self):
        for value in ({"readable": False}, {"readable": True, "text": "12345"},
                      {"readable": True, "text": " "}, {"readable": True, "text": 1}):
            session = Session()
            session.value.update(value)
            expected = DocumentState("frame", "loader", session.value["url"], "complete")
            with self.subTest(value=value), self.assertRaises(ValueError):
                await observe_public_region(session, expected=expected, region="main", max_chars=4)

    async def test_public_region_rejects_unsupported_scope_and_nonweb_before_read(self):
        session = Session()
        expected = DocumentState("frame", "loader", session.value["url"], "complete")
        for document, region, limit in ((expected, "body", 100), (expected, "main", True),
                                        (expected, "main", 100_001),
                                        (replace(expected, url="file:///private"), "main", 100)):
            with self.subTest(region=region, limit=limit), self.assertRaises(ValueError):
                await observe_public_region(session, expected=document, region=region, max_chars=limit)
        self.assertEqual(session.calls, [])


    async def test_public_links_return_candidates_and_explicit_omissions(self):
        session = Session()
        session.value.update(links=[{"label": "Haberler", "url": "https://example.invalid/news"}], omitted=2)
        expected = DocumentState("frame", "loader", session.value["url"], "complete")
        result = await observe_public_links(session, expected=expected, region="main", max_links=1)
        self.assertEqual(result.document, expected)
        self.assertEqual([(link.label, link.url) for link in result.links],
                         [("Haberler", "https://example.invalid/news")])
        self.assertEqual(result.omitted, 2)
        self.assertNotIn("Haberler", repr(result))
        self.assertNotIn("https://example.invalid/news", repr(result.links[0]))

    async def test_public_links_distinguish_empty_and_unavailable(self):
        session = Session()
        expected = DocumentState("frame", "loader", session.value["url"], "complete")
        with self.assertRaises(ValueError):
            await observe_public_links(session, expected=expected, region="main", max_links=10)
        session = Session()
        session.value.update(links=[], omitted=0)
        result = await observe_public_links(session, expected=expected, region="main", max_links=10)
        self.assertEqual(result.links, ())
        self.assertEqual(result.omitted, 0)

    async def test_public_links_reject_malformed_native_results(self):
        link = {"label": "Read", "url": "https://example.invalid/article"}
        for links, omitted in (([link, link], 0), ([link], True), ([link], -1),
                               ([link | {"extra": 1}], 0), ([link | {"label": " "}], 0),
                               ([link | {"url": "javascript:alert(1)"}], 0),
                               ([link | {"url": "https://user:pass@example.invalid/"}], 0)):
            session = Session()
            session.value.update(links=links, omitted=omitted)
            expected = DocumentState("frame", "loader", session.value["url"], "complete")
            with self.subTest(links=links, omitted=omitted), self.assertRaises(ValueError):
                await observe_public_links(session, expected=expected, region="article", max_links=1)

    async def test_public_links_never_reads_stale_or_unsupported_scope(self):
        session = Session()
        expected = DocumentState("frame", "loader", session.value["url"], "complete")
        for document, region, limit in ((expected, "body", 10), (expected, "main", True),
                                        (expected, "main", 101),
                                        (replace(expected, url="file:///private"), "main", 10)):
            with self.subTest(region=region, limit=limit), self.assertRaises(ValueError):
                await observe_public_links(session, expected=document, region=region, max_links=limit)
        self.assertEqual(session.calls, [])
        with self.assertRaises(ValueError):
            await observe_public_links(session, expected=replace(expected, loader_id="old"),
                                       region="main", max_links=10)
        self.assertEqual([method for method, _ in session.calls], ["Page.getFrameTree"])


if __name__ == "__main__":
    unittest.main()
