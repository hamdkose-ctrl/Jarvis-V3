import unittest
from dataclasses import replace

from jarvis.browser_observation import DocumentState, MediaAction, control_video


DOCUMENT = DocumentState("frame", "loader", "https://example.invalid/video", "complete")


def sample(position=2, *, paused=False, duration=30, seeking=False, target=None):
    return {"media": {"position": position, "duration": duration, "paused": paused,
                      "ended": False, "ready_state": 4, "has_source": True},
            "seeking": seeking, "target": target, "ready": "complete"}


class MediaSession:
    def __init__(self, responses=(), *, bound=True):
        self.responses = iter(responses)
        self.bound = bound
        self.calls = []

    def send(self, method, params=None):
        self.calls.append((method, params))
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "frame", "loaderId": "loader", "url": DOCUMENT.url}}}
        if method == "Page.createIsolatedWorld":
            return {"executionContextId": 7}
        if method == "Runtime.evaluate":
            return {"result": {"objectId": "object-1"} if self.bound else {"value": None}}
        if method == "Runtime.callFunctionOn":
            response = next(self.responses)
            if isinstance(response, Exception):
                raise response
            return {"result": {"value": response}}
        if method == "Runtime.releaseObject":
            return {}
        raise AssertionError(method)

    def operations(self):
        return [params["arguments"][0]["value"] for method, params in self.calls
                if method == "Runtime.callFunctionOn"]


class MediaControlTests(unittest.TestCase):
    def test_pause_and_play_use_one_bound_player_and_one_effect(self):
        for action, responses in ((MediaAction.PAUSE, (sample(), sample(paused=True), sample(paused=True))),
                                  (MediaAction.PLAY, (sample(paused=True), sample(), sample(2.2)))):
            with self.subTest(action=action):
                session = MediaSession(responses)
                def admit(target):
                    self.assertEqual(session.operations(), ["inspect"])
                    self.assertIn("object-1", target)
                    session.calls.append(("admit", target))
                    return True
                result = control_video(session, expected=DOCUMENT, action=action, admit=admit, wait_s=0)
                self.assertIsNotNone(result)
                self.assertEqual(result.paused, action is MediaAction.PAUSE)
                self.assertEqual(session.operations(), ["inspect", action.value, "inspect"])
                self.assertEqual(session.calls[-1], ("Runtime.releaseObject", {"objectId": "object-1"}))

    def test_forward_checks_observed_position_and_seek_completion(self):
        for observed, success in ((sample(7), True), (sample(2), False), (sample(7, seeking=True), False)):
            session = MediaSession((sample(), sample(7, seeking=True, target=7), observed))
            result = control_video(session, expected=DOCUMENT, action=MediaAction.FORWARD,
                                   seconds=5, admit=lambda _: True, wait_s=0)
            self.assertEqual(result is not None, success)
            self.assertEqual(session.operations(), ["inspect", "forward", "inspect"])

    def test_stale_denied_missing_media_and_invalid_intervals_never_mutate(self):
        for expected, allow, bound in ((replace(DOCUMENT, loader_id="old"), True, True),
                                       (DOCUMENT, False, True), (DOCUMENT, 1, True), (DOCUMENT, True, False)):
            session = MediaSession((sample(),), bound=bound)
            with self.subTest(expected=expected, allow=allow, bound=bound), self.assertRaises(ValueError):
                control_video(session, expected=expected, action=MediaAction.PAUSE, admit=lambda _: allow)
            self.assertNotIn("pause", session.operations())
        for seconds in (None, 0, True, float("nan"), float("inf"), -1):
            session = MediaSession()
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                control_video(session, expected=DOCUMENT, action=MediaAction.FORWARD,
                              seconds=seconds, admit=lambda _: True)
            self.assertEqual(session.calls, [])

    def test_unknown_effect_is_never_retried(self):
        for response in (None, OSError("connection lost")):
            session = MediaSession((sample(), response))
            self.assertIsNone(control_video(session, expected=DOCUMENT, action=MediaAction.PLAY,
                                            admit=lambda _: True, wait_s=0))
            self.assertEqual(session.operations(), ["inspect", "play"])
            self.assertEqual(session.calls[-1][0], "Runtime.releaseObject")
        session = MediaSession((sample(paused=True), sample(), sample()))
        self.assertIsNone(control_video(session, expected=DOCUMENT, action=MediaAction.PLAY,
                                        admit=lambda _: True, wait_s=0))

    def test_forward_unknown_duration_and_out_of_range_refused_before_admission(self):
        for before in (sample(duration=None), sample(position=29)):
            session = MediaSession((before,))
            with self.assertRaises(ValueError):
                control_video(session, expected=DOCUMENT, action=MediaAction.FORWARD, seconds=5,
                              admit=lambda _: self.fail("unexpected admission"))
            self.assertEqual(session.operations(), ["inspect"])
