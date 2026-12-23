import unittest
from unittest.mock import MagicMock, patch
from concurrent.futures import ThreadPoolExecutor

from jarvis.web.browser_session import open_isolated_browser
from jarvis.web.browser_observation import DocumentState


class OwnedBrowserTests(unittest.TestCase):
    def setUp(self):
        self.manager = MagicMock()
        self.driver = self.manager.__enter__.return_value
        self.browser = self.driver.chromium.launch.return_value
        self.context = self.browser.new_context.return_value
        self.page = self.context.new_page.return_value
        self.page.is_closed.return_value = False
        self.cdp = self.context.new_cdp_session.return_value

    def test_one_explicit_url_binds_a_single_target(self):
        from jarvis.web.browser_session import _single_explicit_url

        target = "https://example.invalid/fixture"
        self.assertTrue(_single_explicit_url(f'Open "{target}"', target))
        self.assertFalse(_single_explicit_url("No explicit URL", target))
        self.assertFalse(_single_explicit_url("https://example.invalid/other", target))
        self.assertFalse(_single_explicit_url(f"Choose {target} or https://other.invalid/fixture", target))

    def test_explicit_target_fields_must_match_complete_inventory(self):
        from jarvis.web.browser_session import _exact_explicit_urls, _quoted_fields_match

        left = "https://left.invalid/fixture"
        right = "https://right.invalid/fixture"
        self.assertTrue(_exact_explicit_urls(f"Compare {left} {right}", (left, right)))
        self.assertTrue(_exact_explicit_urls(f'Open {left} and "{right}"; read the quoted tab.', (left, right)))
        self.assertFalse(_exact_explicit_urls(f"{left} {right}", (left,)))
        self.assertFalse(_exact_explicit_urls(f"{left} {left}", (left, right)))
        self.assertTrue(_quoted_fields_match('Read "Exact title"', ("Exact title",), (100,)))
        self.assertFalse(_quoted_fields_match('Read Exact title', ("Exact title",), (100,)))
        self.assertFalse(_quoted_fields_match('Options "Alpha" "Beta"', ("Alpha",), (100,)))
        self.assertFalse(_quoted_fields_match('Read "Alpha" "', ("Alpha",), (100,)))

    def test_public_transport_pins_the_checked_address_and_keeps_tls_hostname(self):
        from jarvis.web import browser_session as reader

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
        from jarvis.web import browser_session as reader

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



    def test_research_only_accepts_bounded_abstracts_for_exact_archive_articles(self):
        from jarvis.web import browser_session as reader
        approved = "https://arxiv.org/abs/1807.06209"
        with patch.object(reader, "_fetch_public_body", return_value=b"x" * 100_000) as get, \
                patch.object(reader, "_open_isolated_pages") as pages:
            chrome = MagicMock()
            pages.return_value.__enter__.return_value = ({approved: chrome}, None)
            self.assertIs(reader._read_research_observation(approved),
                          chrome.public_abstract.return_value)
            get.assert_called_once_with("arxiv.org", "/abs/1807.06209", media="text/html",
                                        max_bytes=reader._MAX_RESEARCH_ARCHIVE_BYTES)
            chrome.public_observation.assert_not_called()
        for url in ("https://arxiv.org/search", "https://example.com/abs/1807.06209"):
            with patch.object(reader, "_open_public_snapshot") as ordinary:
                reader._read_research_observation(url)
                ordinary.assert_called_once_with(url)
        with patch.object(reader, "_fetch_public_body", return_value=b"x" * 300_000), \
                patch.object(reader, "_open_isolated_pages") as pages:
            with self.assertRaises(ValueError):
                reader._read_research_observation(approved)
            pages.assert_not_called()

    def test_research_preserves_healthy_source_when_browser_read_fails(self):
        from contextlib import contextmanager
        from datetime import datetime, timezone
        from unittest.mock import Mock

        from jarvis.web import browser_session as reader
        from jarvis.web.web_evidence import PageObservation

        errors = reader._playwright_read_errors()
        if errors:
            error_type = errors[0]
        else:
            class UnavailableBrowser(Exception):
                pass
            error_type = UnavailableBrowser

        urls = ("https://example.com/a", "https://example.org/b")

        @contextmanager
        def snapshot(url):
            if url == urls[0]:
                raise error_type("Browser observation unavailable")
            page = Mock()
            page.public_observation.return_value = PageObservation(
                url, "fixture", datetime.now(timezone.utc), "Battery evidence is available.")
            yield page

        with (patch.object(reader, "_open_public_snapshot", side_effect=snapshot),
              patch.object(reader, "_playwright_read_errors", return_value=(error_type,))):
            rows = reader.read_public_research(urls, "battery")
        self.assertEqual([(row["url"], row["status"]) for row in rows],
                         [(urls[0], "unreadable"), (urls[1], "observed")])

    def test_public_link_resolves_only_one_exact_observed_label_without_navigation(self):
        from jarvis.web import browser_session as reader
        from jarvis.web.browser_observation import LinkCandidate, PublicLinks

        source = "https://www.iana.org/help/example-domains"
        expected = DocumentState("frame", "loader", source, "complete")
        destination = "https://www.iana.org/domains/reserved"
        label = "Reserved Domains"
        exact = LinkCandidate(label, destination)
        close = LinkCandidate("Reserved Domains archive", "https://www.iana.org/help/")
        foreign = LinkCandidate(label, "https://www.w3.org/about/")
        invalid = LinkCandidate(label, "https://www.iana.org/help/?private=1")
        cases = (
            ((exact, close), 0, destination),
            ((exact, foreign), 0, None),
            ((close,), 0, None),
            ((invalid,), 0, None),
            ((exact,) + (close,) * 99, 1, None),
        )
        for links, omitted, result in cases:
            with (self.subTest(result=result, omitted=omitted),
                patch.object(reader, "observe_document", return_value=expected),
                patch.object(reader, "observe_public_links",
                             return_value=PublicLinks(expected, links, omitted, "main", 100)),
            ):
                owned = reader._OwnedPage(self.page, self.cdp, source)
                if result is None:
                    with self.assertRaises(ValueError):
                        owned.public_link(label)
                else:
                    self.assertEqual(owned.public_link(label), result)
                self.page.goto.assert_not_called()


    def test_read_link_uses_only_observed_same_origin_destination(self):
        from contextlib import contextmanager
        from jarvis.web import browser_session as reader

        source = "https://www.iana.org/help/example-domains"
        target = "https://www.iana.org/domains/reserved"
        quote = "Verified excerpt from the selected destination."
        label = "Reserved Domains"

        for candidate in (target, source, "https://www.w3.org/about/",
                          "https://www.iana.org/help/?q=fixture"):
            with self.subTest(candidate=candidate):
                opens = []
                closed = []

                @contextmanager
                def snapshot(url):
                    self.assertEqual(opens, closed)
                    opens.append(url)
                    try:
                        yield MagicMock(public_link=MagicMock(return_value=candidate))
                    finally:
                        closed.append(url)

                with (patch.object(reader, "_open_public_snapshot", side_effect=snapshot),
                      patch.object(reader, "_read_public_excerpt", return_value=quote) as read):
                    if candidate == target:
                        self.assertEqual(reader._read_linked_excerpt(source, label), (target, quote))
                        read.assert_called_once_with(target)
                    else:
                        with self.assertRaises(ValueError):
                            reader._read_linked_excerpt(source, label)
                        read.assert_not_called()
                    self.assertEqual(opens, [source])
                    self.assertEqual(closed, [source])


    def test_turkish_public_search_uses_fixed_endpoint_and_never_opens_results(self):
        from jarvis.web import browser_session as reader
        from urllib.parse import parse_qs, urlsplit

        with (patch.object(reader, "_PublicHTTPS") as connect,
              patch.object(reader, "open_isolated_browser") as chrome):
            conn = connect.return_value
            response = conn.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.headers.get_content_type.return_value = "application/json"
            response.headers.get.return_value = "identity"
            response.read.return_value = (
                b'{"pages":[{"title":"Ankara","key":"Ankara","id":77658,"excerpt":"do not show me",'
                b'"url":"https://not-used.invalid/"}]}')
            search = reader._search_turkish_wikipedia
            self.assertEqual(search("Ankara merkez"), '[["Ankara","Ankara",77658]]')
            connect.assert_called_once_with("tr.wikipedia.org", timeout=8)
            method, path = conn.request.call_args.args
            self.assertEqual(method, "GET")
            self.assertEqual(urlsplit(path).path, "/w/rest.php/v1/search/page")
            self.assertEqual(parse_qs(urlsplit(path).query), {"q": ["Ankara merkez"], "limit": ["5"]})
            self.assertNotIn("Cookie", conn.request.call_args.kwargs["headers"])
            response.read.assert_called_once_with(reader._MAX_BYTES + 1)
            for bad in ("Ankara&limit=50", "someone@example.org", " Ankara", "a\nb"):
                with self.assertRaises(ValueError):
                    search(bad)
            self.assertEqual(conn.request.call_count, 1)
            chrome.assert_not_called()


    def test_search_choice_binding_expires_and_cannot_cross_sessions(self):
        from types import SimpleNamespace
        from jarvis.web import browser_session as reader

        browser = reader.BrowserWorker()
        request = SimpleNamespace(session_id="one", owner_id="owner", profile_id="profile")
        other = SimpleNamespace(session_id="other", owner_id="owner", profile_id="profile")
        arm = browser.offer_search_results
        take = browser._take_search_choice
        rows = '[["Ankara","Ankara",77658]]'
        with patch.object(reader, "monotonic") as clock:
            clock.return_value = 10
            arm(request, rows)
            for origin, title in ((other, "Ankara"), (request, "Invented")):
                with self.assertRaises(ValueError):
                    take(origin, title)
            browser.clear_search_results()
            with self.assertRaises(ValueError):
                take(request, "Ankara")
            arm(request, '[["Ankara","Ankara",77658],["Ankara","Other",77659]]')
            with self.assertRaises(ValueError):
                take(request, "Ankara")
            arm(request, rows)
            self.assertEqual(take(request, "Ankara"), ("Ankara", 77658))
            with self.assertRaises(ValueError):
                take(request, "Ankara")
            arm(request, rows)
            clock.return_value = 400
            with self.assertRaises(ValueError):
                take(request, "Ankara")


    def test_selected_page_requires_exact_wiki_identity_and_clean_excerpt(self):
        from urllib.parse import parse_qs, urlsplit
        from jarvis.web import browser_session as reader

        original = dict(ns=0, pageid=77658, title="Ankara", extract="Verified public introduction.")
        for changes in ({}, {"pageid": 77659}, {"title": "Different"}, {"ns": 1},
                        {"missing": True}, {"extract": None}):
            with self.subTest(changes=changes), patch.object(reader, "_wiki_json",
                    return_value={"query": {"pages": [{**original, **changes}]}}) as fetch:
                if changes:
                    with self.assertRaises(ValueError):
                        reader._read_wiki_result("Ankara", 77658)
                else:
                    self.assertEqual(reader._read_wiki_result("Ankara", 77658),
                                     "https://tr.wikipedia.org/wiki/Ankara\nVerified public introduction.")
                path = urlsplit(fetch.call_args.args[0])
                self.assertEqual(path.path, "/w/api.php")
                self.assertEqual(parse_qs(path.query)["pageids"], ["77658"])
                self.assertNotIn("redirects", parse_qs(path.query))


    def test_form_fill_is_bound_to_one_label_and_never_submits(self):
        from jarvis.web import browser_session as reader
        from jarvis.web.browser_observation import FormField

        source = "https://www.iana.org/help/example-domains"
        document = DocumentState("frame", "loader", source, "complete")
        field = FormField("example", "search", "q", "Search", "search", source, "get")
        duplicate = FormField("example", "other", "second", "Search", "text", source, "get")
        owned = reader._OwnedPage(self.page, self.cdp, source)
        for fields in ((field,), (), (field, duplicate)):
            with (self.subTest(fields=fields),
                  patch.object(reader, "observe_document", return_value=document),
                  patch.object(reader, "observe_form_fields", return_value=fields) as observe,
                  patch.object(reader, "fill_form_field", return_value=True) as fill):
                run = owned.fill_public_form
                may_apply = lambda _: True
                if fields == (field,):
                    self.assertIs(run("example", "Search", "Ankara", may_apply), True)
                    observe.assert_called_once_with(self.cdp, expected=document, form_id="example")
                    fill.assert_called_once_with(self.cdp, expected=document, selected=field,
                                                 text="Ankara", admit=fill.call_args.kwargs["admit"])
                    self.assertTrue(fill.call_args.kwargs["admit"]("checked-binding"))
                    self.assertFalse(fill.call_args.kwargs["admit"]("checked-binding"))
                else:
                    with self.assertRaises(ValueError):
                        run("example", "Search", "Ankara", may_apply)
                    fill.assert_not_called()
                self.page.goto.assert_not_called()


    def test_selected_tab_uses_exact_url_and_same_loaded_document(self):
        from jarvis.web import browser_session as reader
        from jarvis.web.browser_observation import TabCandidate

        first = "https://www.iana.org/help/example-domains"
        second = "https://www.iana.org/help/abuse-answers"
        tabs = (TabCandidate("scope", "first", "Same title", first),
                TabCandidate("scope", "second", "Same title", second))
        original = DocumentState("frame", "loader", second, "complete")
        replaced = DocumentState("frame", "new-loader", second, "complete")
        first_page, second_page = MagicMock(), MagicMock()
        for candidates, after, expected in (
            (tabs, original, "Selected excerpt"),
            (tabs, replaced, None),
            ((tabs[1], TabCandidate("scope", "other", "Same title", second)), original, None),
        ):
            with (self.subTest(after=after, count=len(candidates)),
                  patch.object(reader, "observe_tabs", return_value=candidates),
                  patch.object(reader, "bind_tab", side_effect=(original, after)) as bind):
                second_page.public_excerpt.return_value = "Selected excerpt"
                select = reader._selected_tab_excerpt
                pages = {first: first_page, second: second_page}
                if expected is None:
                    with self.assertRaises(ValueError):
                        select(pages, MagicMock(), "scope", second)
                else:
                    self.assertEqual(select(pages, MagicMock(), "scope", second), expected)
                    self.assertEqual(bind.call_count, 2)
                    for call in bind.call_args_list:
                        self.assertIs(call.args[0], second_page._cdp)
                        self.assertEqual(call.kwargs["selected"], tabs[1])
                first_page.public_excerpt.assert_not_called()


    def test_two_snapshot_routes_are_bound_to_their_own_tab_and_used_once(self):
        from jarvis.web import browser_session as reader
        from types import SimpleNamespace

        first = "https://www.iana.org/help/example-domains"
        second = "https://www.iana.org/help/abuse-answers"
        page_one, page_two = MagicMock(), MagicMock()
        self.context.new_page.side_effect = (page_one, page_two)
        with (patch.object(reader, "_playwright", return_value=self.manager),
              reader._open_isolated_pages({first: b"ONE", second: b"TWO"})):
            _, apply = self.context.route.call_args.args

            def request(url, frame, method="GET"):
                route = MagicMock(request=SimpleNamespace(
                    url=url, frame=frame, method=method, is_navigation_request=lambda: True))
                apply(route)
                return route

            request(first, page_two.main_frame).abort.assert_called_once()
            request(second, page_two.main_frame, method="POST").abort.assert_called_once()
            allowed = request(first, page_one.main_frame)
            self.assertEqual(allowed.fulfill.call_args.kwargs["body"], b"ONE")
            request(first, page_one.main_frame).abort.assert_called_once()
            allowed = request(second, page_two.main_frame)
            self.assertEqual(allowed.fulfill.call_args.kwargs["body"], b"TWO")
            request("https://www.iana.org/help/", page_one.main_frame).abort.assert_called_once()


    def test_youtube_identity_is_exact_and_does_not_open_the_player(self):
        import json
        from urllib.parse import parse_qs, urlsplit
        from jarvis.web import browser_session as reader

        video = "M7lc1UVf-VE"
        canonical = "https://www.youtube.com/watch?v=" + video
        body = {"provider_name": "YouTube", "provider_url": "https://www.youtube.com/",
                "type": "video", "title": "Public Developer Sample",
                "html": '<iframe src="https://www.youtube.com/embed/' + video + '?feature=oembed"></iframe>'}
        read = reader._read_youtube_identity
        common = (patch.object(reader, "_fetch_public_body", return_value=json.dumps(body).encode()),
                  patch.object(reader, "open_isolated_browser"))
        with common[0] as fetch, common[1] as browser:
            self.assertEqual(read("https://youtu.be/" + video), "Public Developer Sample")
            host, path = fetch.call_args.args
            self.assertEqual(host, "www.youtube.com")
            self.assertEqual(urlsplit(path).path, "/oembed")
            self.assertEqual(parse_qs(urlsplit(path).query), {"url": [canonical], "format": ["json"]})
            for url in (canonical + "&list=extra", "https://youtube.invalid/watch?v=" + video,
                        "https://youtu.be/" + video + "?tracking=true"):
                with self.assertRaises(ValueError):
                    read(url)
            self.assertEqual(fetch.call_count, 1)
            browser.assert_not_called()


    def test_youtube_refuses_metadata_with_different_or_multiple_embeds(self):
        import json
        from jarvis.web import browser_session as reader

        url = "https://www.youtube.com/watch?v=M7lc1UVf-VE"
        valid = '<iframe src="https://www.youtube.com/embed/M7lc1UVf-VE"></iframe>'
        for markup in (valid.replace("M7lc1UVf-VE", "dQw4w9WgXcQ"),
                       valid + valid, valid.replace("www.youtube.com", "example.com"),
                       '<iframe src="https://www.youtube.com/embed/M7lc1UVf-VE" src="wrong"></iframe>'):
            with self.subTest(markup=markup), patch.object(reader, "_fetch_public_body", return_value=json.dumps({
                    "provider_name": "YouTube", "provider_url": "https://www.youtube.com/",
                    "type": "video", "title": "Sample", "html": markup}).encode()):
                with self.assertRaises(ValueError):
                    reader._read_youtube_identity(url)


    def test_single_owned_profile_and_exact_cleanup(self):
        state = DocumentState("frame", "loader", "about:blank", "complete")
        with (patch("jarvis.web.browser_session._playwright", return_value=self.manager),
              patch("jarvis.web.browser_session.observe_document", return_value=state) as read):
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
        with patch("jarvis.web.browser_session._playwright", return_value=self.manager):
            with self.assertRaises(OSError), open_isolated_browser():
                self.fail("partial setup must never be usable")
        self.context.close.assert_called_once()
        self.browser.close.assert_called_once()

    def test_foreign_thread_and_closed_page_are_rejected(self):
        with (patch("jarvis.web.browser_session._playwright", return_value=self.manager),
              patch("jarvis.web.browser_session.observe_document") as read,
              open_isolated_browser() as session):
            with ThreadPoolExecutor(max_workers=1) as pool:
                with self.assertRaises(OSError):
                    pool.submit(session.document).result(timeout=3)
            self.page.is_closed.return_value = True
            with self.assertRaises(OSError):
                session.document()
            read.assert_not_called()


    def test_nested_scope_cannot_start_a_second_driver_on_same_thread(self):
        with patch("jarvis.web.browser_session._playwright", return_value=self.manager) as launch:
            with open_isolated_browser():
                with self.assertRaises(OSError), open_isolated_browser():
                    self.fail("nested browser owner admitted")
                launch.assert_called_once_with()
            with open_isolated_browser():
                pass
            self.assertEqual(launch.call_count, 2)
