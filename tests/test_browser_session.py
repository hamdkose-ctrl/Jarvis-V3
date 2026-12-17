import unittest
from unittest.mock import MagicMock, patch
from concurrent.futures import ThreadPoolExecutor

from jarvis.browser_session import open_isolated_browser
from jarvis.browser_observation import DocumentState


class OwnedBrowserTests(unittest.TestCase):
    def setUp(self):
        self.manager = MagicMock()
        self.driver = self.manager.__enter__.return_value
        self.browser = self.driver.chromium.launch.return_value
        self.context = self.browser.new_context.return_value
        self.page = self.context.new_page.return_value
        self.page.is_closed.return_value = False
        self.cdp = self.context.new_cdp_session.return_value

    def test_single_owned_profile_and_exact_cleanup(self):
        state = DocumentState("frame", "loader", "about:blank", "complete")
        with (patch("jarvis.browser_session._playwright", return_value=self.manager),
              patch("jarvis.browser_session.observe_document", return_value=state) as read):
            with open_isolated_browser() as session:
                self.assertEqual(session.document(), state)
                self.context.new_cdp_session.assert_called_once_with(self.page)
                read.assert_called_once_with(self.cdp)
            with self.assertRaises(OSError):
                session.document()
        launch = self.driver.chromium.launch.call_args.kwargs
        self.assertNotIn("user_data_dir", launch)
        self.assertTrue(launch["chromium_sandbox"])
        config = self.browser.new_context.call_args.kwargs
        self.assertEqual(config["offline"], True)
        self.assertEqual(config["service_workers"], "block")
        self.assertFalse(config["accept_downloads"])
        _, handler = self.context.route.call_args.args
        request = MagicMock()
        handler(request)
        request.abort.assert_called_once_with()
        self.cdp.detach.assert_called_once_with()
        self.context.close.assert_called_once_with()
        self.browser.close.assert_called_once_with()
        self.manager.__exit__.assert_called_once()

    def test_setup_failure_releases_prior_resources(self):
        self.context.new_cdp_session.side_effect = OSError("native session unavailable")
        with patch("jarvis.browser_session._playwright", return_value=self.manager):
            with self.assertRaises(OSError), open_isolated_browser():
                self.fail("partial setup must never be usable")
        self.context.close.assert_called_once()
        self.browser.close.assert_called_once()

    def test_foreign_thread_and_closed_page_are_rejected(self):
        with (patch("jarvis.browser_session._playwright", return_value=self.manager),
              patch("jarvis.browser_session.observe_document") as read,
              open_isolated_browser() as session):
            with ThreadPoolExecutor(max_workers=1) as pool:
                with self.assertRaises(OSError):
                    pool.submit(session.document).result(timeout=3)
            self.page.is_closed.return_value = True
            with self.assertRaises(OSError):
                session.document()
            read.assert_not_called()


    def test_nested_scope_cannot_start_a_second_driver_on_same_thread(self):
        with patch("jarvis.browser_session._playwright", return_value=self.manager) as launch:
            with open_isolated_browser():
                with self.assertRaises(OSError), open_isolated_browser():
                    self.fail("nested browser owner admitted")
                launch.assert_called_once_with()
            with open_isolated_browser():
                pass
            self.assertEqual(launch.call_count, 2)
