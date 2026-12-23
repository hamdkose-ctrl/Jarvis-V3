"""The visible YouTube window owns only its own Chrome context."""
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

from jarvis.web import youtube


class YouTubeWindowTests(unittest.TestCase):
    def test_window_is_not_created_without_live_admission(self):
        url = "https://youtu.be/M7lc1UVf-VE"
        factory = MagicMock()
        player = youtube.OwnedYouTubeWindow(factory)
        try:
            self.assertIs(player.show(url, lambda _: False), False)
            factory.assert_not_called()
        finally:
            player.close()

    def test_verified_window_uses_exact_url_and_closes_without_reopening(self):
        url = "https://youtu.be/M7lc1UVf-VE"
        canonical = "https://www.youtube.com/watch?v=M7lc1UVf-VE"
        factory = MagicMock()
        chromium = factory.return_value.__enter__.return_value.chromium
        chrome = chromium.launch.return_value
        chrome.is_connected.return_value = True
        context = chrome.new_context.return_value
        page = context.new_page.return_value
        page.is_closed.return_value = False
        page.url = canonical
        page.goto.return_value.ok = True
        page.goto.return_value.url = canonical
        admit = MagicMock(return_value=True)
        player = youtube.OwnedYouTubeWindow(factory)
        try:
            self.assertIs(player.show(url, admit), True)
            chromium.launch.assert_called_once_with(channel="chrome", headless=False, chromium_sandbox=True,
                                                    timeout=15_000, args=["--disable-background-networking"])
            page.goto.assert_called_once_with(canonical, wait_until="domcontentloaded", timeout=12_000)
            self.assertIs(player.show(url, admit), False)
            admit.assert_called_once_with(canonical)
            page.evaluate.assert_not_called()
        finally:
            player.close()
        context.close.assert_called_once_with()
        chrome.close.assert_called_once_with()


    def test_top_level_redirect_is_rejected_but_player_resources_unchanged(self):
        url = "https://www.youtube.com/watch?v=M7lc1UVf-VE"
        factory = MagicMock()
        context = factory.return_value.__enter__.return_value.chromium.launch.return_value.new_context.return_value
        page = context.new_page.return_value
        page.main_frame = SimpleNamespace(parent_frame=None)
        page.goto.return_value.url = "https://consent.youtube.com/"
        page.goto.return_value.ok = True
        player = youtube.OwnedYouTubeWindow(factory)
        try:
            self.assertIsNone(player.show(url, lambda _: True))
            _, gate = context.route.call_args.args
            for target, frame, method, allowed in (
                (url, page.main_frame, "GET", True),
                ("https://consent.youtube.com/", page.main_frame, "GET", False),
                (url, object(), "POST", False),
                ("https://www.youtube.com/embed/M7lc1UVf-VE", SimpleNamespace(parent_frame=page.main_frame), "GET", True),
            ):
                with self.subTest(target=target, method=method):
                    route = MagicMock(request=SimpleNamespace(url=target, frame=frame, method=method,
                                                              is_navigation_request=lambda: True))
                    gate(route)
                    self.assertEqual(route.continue_.call_count, int(allowed))
                    self.assertEqual(route.abort.call_count, int(not allowed))
            context.close.assert_called_once_with()
        finally:
            player.close()


    def test_control_never_accepts_a_different_video_ad_or_failed_admission(self):
        target = "https://www.youtube.com/watch?v=M7lc1UVf-VE"
        factory = MagicMock()
        chrome = factory.return_value.__enter__.return_value.chromium.launch.return_value
        chrome.is_connected.return_value = True
        page = chrome.new_context.return_value.new_page.return_value
        page.is_closed.return_value = False
        page.url = target
        page.goto.return_value.ok = True
        page.goto.return_value.url = target
        player = youtube.OwnedYouTubeWindow(factory)
        try:
            self.assertIs(player.show(target, lambda _: True), True)
            action = player.control
            admit = MagicMock(return_value=True)
            self.assertIs(action("https://youtu.be/dQw4w9WgXcQ", "play", admit), False)
            admit.assert_not_called()
            page.evaluate.return_value = None
            self.assertIs(action(target, "play", admit), False)
            admit.assert_not_called()
            page.locator.assert_not_called()
        finally:
            player.close()


    def test_native_media_actions_verify_fresh_state_without_retry(self):
        target = "https://www.youtube.com/watch?v=M7lc1UVf-VE"
        for operation, before_paused, after_paused, delta, elapsed, rate, observed, expected, settling in (
            ("play", True, False, 0.3, 0.3, 1, True, True, None),
            ("pause", False, True, 0.05, 0.05, 1, True, True, None),
            ("forward", True, True, 5.0, 0.08, 1, True, True, None),
            ("forward", False, False, 5.2, 0.10, 2, True, True, None),
            ("forward", False, False, 4.2, 2.1, 2, True, None, None),
            ("forward", False, False, 5.0, 2.5, 2, True, None, None),
            ("play", True, False, 0.3, 0.3, 1, False, None, None),
            ("forward", False, False, 5.2, 0.20, 1, True, True, "buffer"),
            ("forward", False, False, 5.2, 0.20, 1, True, None, "changed-document"),
            ("forward", False, False, 5.2, 0.20, 1, False, None, "buffer"),
        ):
            with self.subTest(operation=operation, expected=expected):
                factory = MagicMock()
                chrome = factory.return_value.__enter__.return_value.chromium.launch.return_value
                chrome.is_connected.return_value = True
                page = chrome.new_context.return_value.new_page.return_value
                page.is_closed.return_value = False
                page.url = target
                page.goto.return_value.ok = True
                page.goto.return_value.url = target
                button = page.locator.return_value
                button.count.return_value = 1
                button.is_visible.return_value = True
                before = dict(epoch=1, paused=before_paused, changing=False,
                              ended=False, ready=4, duration=100, position=10,
                              rate=rate, time=1)
                after = (dict(before, paused=after_paused, position=10 + delta, time=1 + elapsed)
                         if observed else None)
                interim = ()
                if settling is not None:
                    interim = (dict(before, ready=1, changing=True, position=15,
                                    time=1.04, epoch=2 if settling == "changed-document" else 1),)
                page.evaluate.side_effect = (before, before, *interim, after)
                player = youtube.OwnedYouTubeWindow(factory)
                admit = MagicMock(return_value=True)
                try:
                    self.assertIs(player.show(target, lambda _: True), True)
                    self.assertIs(player.control(target, operation, admit), expected)
                    admit.assert_called_once()
                    if operation == "forward":
                        button.press.assert_called_once_with("ArrowRight", timeout=1500)
                        button.click.assert_not_called()
                    else:
                        button.click.assert_called_once_with(timeout=1500)
                        button.press.assert_not_called()
                finally:
                    player.close()


    def test_youtube_search_only_opens_native_results_and_never_selects_a_video(self):
        factory = MagicMock()
        chrome = factory.return_value.__enter__.return_value.chromium.launch.return_value
        page = chrome.new_context.return_value.new_page.return_value
        page.is_closed.return_value = False
        page.url = "https://www.youtube.com/results?search_query=YouTube+Developers"
        page.goto.return_value.ok = True
        page.goto.return_value.url = page.url
        player = youtube.OwnedYouTubeWindow(factory)
        admit = MagicMock(return_value=True)
        try:
            self.assertIs(player.search("YouTube Developers", admit), True)
            admit.assert_called_once_with(page.url)
            page.locator.return_value.first.wait_for.assert_called_once_with(state="visible", timeout=7000)
            page.locator.return_value.click.assert_not_called()
            page.evaluate.assert_not_called()
        finally:
            player.close()
