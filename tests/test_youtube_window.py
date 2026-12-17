"""The visible YouTube window owns only its own Chrome context."""
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

from jarvis import youtube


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
