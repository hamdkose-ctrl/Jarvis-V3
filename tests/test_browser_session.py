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

    def test_public_transport_pins_the_checked_address_and_keeps_tls_hostname(self):
        from jarvis import browser_session as reader

        with patch.object(reader.socket, "getaddrinfo") as dns, \
                patch.object(reader.socket, "create_connection") as connect, \
                patch.object(reader.ssl, "create_default_context") as tls:
            row = lambda address: (reader.socket.AF_INET, reader.socket.SOCK_STREAM,
                                   reader.socket.IPPROTO_TCP, "", (address, 443))
            dns.return_value = [row("93.184.216.34"), row("192.168.0.1")]
            with self.assertRaises(OSError):
                reader._PublicHTTPS("www.w3.org", timeout=8).connect()
            connect.assert_not_called()
            tls.assert_not_called()
            dns.reset_mock()
            dns.return_value = [row("93.184.216.34")]
            connection = reader._PublicHTTPS("www.w3.org", timeout=8)
            connection.connect()
            dns.assert_called_once()
            connect.assert_called_once_with(("93.184.216.34", 443), timeout=8)
            tls.return_value.wrap_socket.assert_called_once_with(connect.return_value, server_hostname="www.w3.org")
            self.assertIs(connection.sock, tls.return_value.wrap_socket.return_value)


    def test_public_read_never_follows_redirects_or_renders_oversize_data(self):
        from jarvis import browser_session as reader

        for status, media, encoding, body in (
            (302, "text/html", "identity", b"redirect"),
            (200, "application/octet-stream", "identity", b"unsupported"),
            (200, "text/html", "gzip", b"unsupported"),
            (200, "text/html", "identity", b"x" * (reader._MAX_BYTES + 1)),
        ):
            with self.subTest(status=status, media=media, encoding=encoding, size=len(body)):
                with patch.object(reader, "_PublicHTTPS") as open_http, \
                        patch.object(reader, "open_isolated_browser") as chrome:
                    conn = open_http.return_value
                    response = conn.getresponse.return_value.__enter__.return_value
                    response.status = status
                    response.headers.get_content_type.return_value = media
                    response.headers.get.return_value = encoding
                    response.read.return_value = body
                    with self.assertRaises(OSError):
                        reader._read_public_excerpt("https://www.iana.org/help/example-domains")
                    open_http.assert_called_once_with("www.iana.org", timeout=8)
                    conn.request.assert_called_once_with("GET", "/help/example-domains",
                                                         headers={"Accept": "text/html", "Accept-Encoding": "identity"})
                    chrome.assert_not_called()
                    conn.close.assert_called_once_with()
                    if status == 200 and media == "text/html" and encoding == "identity":
                        response.read.assert_called_once_with(reader._MAX_BYTES + 1)
                    else:
                        response.read.assert_not_called()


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
