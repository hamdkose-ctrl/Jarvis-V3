import unittest
from dataclasses import replace

from jarvis.browser_observation import DocumentState, VideoState, observe_document, observe_video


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


if __name__ == "__main__":
    unittest.main()
