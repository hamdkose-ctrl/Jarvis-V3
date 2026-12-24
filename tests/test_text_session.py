"""Run the text loop against the real Brain, profile store and a controlled model."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Thread
from time import perf_counter
from unittest.mock import ANY, patch
from uuid import uuid4

from jarvis.__main__ import main, text_session
from jarvis.conversation_view import Control
from jarvis.core_goals import GoalCore
from jarvis.credentials import ProfileSecrets
from jarvis.desktop_session import DesktopResult, DesktopSession
from jarvis.recall.memory import Memory
from jarvis.paths import ProfilePaths
from jarvis.providers.provider import (ModelAccess, ModelClass, ModelReply, ModelRoute, ProviderBinding,
                             ProviderError, ProviderHub, ProviderProblem)
from jarvis.request import RequestOrigin, RequestSource
from jarvis.windows_worker import FOREGROUND_FORM, FOREGROUND_SELECT, MENU_EXPAND


class PersonalLaunchTests(unittest.TestCase):
    def launch(self, *argv):
        with tempfile.TemporaryDirectory() as root:
            profile = ProfilePaths(Path(root) / "fixture")
            with (patch("jarvis.__main__.sys.argv", ["jarvis", *argv]),
                  patch("jarvis.__main__.development_profile", return_value=profile),
                  patch("jarvis.__main__.text_session", return_value=0) as session):
                self.assertEqual(main(), 0)
            return session.call_args.kwargs

    def reject(self, *argv):
        with (patch("jarvis.__main__.sys.argv", ["jarvis", *argv]),
              patch("jarvis.__main__.development_profile") as profile,
              patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit) as error):
            main()
        self.assertEqual(error.exception.code, 2)
        profile.assert_not_called()

    def test_personal_launch_uses_gemini_then_cloudflare_without_expanded_recall(self):
        args = self.launch()
        self.assertEqual((args["route"].provider_id, args["route"].model_id),
                         ("gemini", "gemini-3.5-flash-lite"))
        self.assertEqual(tuple(route.provider_id for route in args["hub"].alternatives_for(args["route"])),
                         ("cloudflare",))
        self.assertTrue(args["allow_alternative"])
        self.assertFalse(args["allow_remote_recall"])
        self.assertFalse(args["allow_direct_model"])

    def test_personal_memory_permission_does_not_enable_alternate_by_itself(self):
        args = self.launch("--provider", "groq", "--model", "openai/gpt-oss-20b",
                           "--allow-remote-recall")
        self.assertTrue(args["allow_remote_recall"])
        self.assertFalse(args["allow_alternative"])

    def test_gemini_rejects_expanded_recall_before_opening_profile(self):
        self.reject("--allow-remote-recall")
        self.reject("--provider", "gemini", "--model", "gemini-3.5-flash-lite",
                    "--allow-remote-recall")

    def test_local_only_selects_local_without_egress_or_fallback(self):
        from jarvis.providers.llama_cpp_adapter import LocalModel, LocalSelection
        with tempfile.TemporaryDirectory() as root:
            model = Path(root) / "installed.gguf"
            model.write_bytes(b"GGUF-fixture")
            selection = LocalSelection(LocalModel("installed-fixture", model, model.stat().st_size), True)
            with (patch("jarvis.__main__.select_local_model", return_value=selection) as select,
                  patch("jarvis.__main__.WindowsResourceProbe") as probe):
                args = self.launch("--local-only")
                select.assert_called_once_with(probe.return_value.sample.return_value, model_id=None)
        self.assertEqual(args["route"].provider_id, "llama.cpp")
        self.assertEqual(args["route"].model_id, "installed-fixture")
        self.assertIs(args["route"].access, ModelAccess.LOCAL)
        self.assertFalse(args["allow_alternative"])
        self.assertFalse(args["allow_remote_recall"])
        for other in (
                ("--allow-free-alternative",), ("--allow-remote-recall",),
                ("--provider", "gemini", "--model", "gemini-3.5-flash-lite"),
                ("--task-class", "vision"), ("--list-preferences",),
                ("--configure-free", "gemini"), ("--control", "pc.set_volume", "30")):
            with self.subTest(other=other):
                self.reject("--local-only", *other)

    def test_missing_local_inventory_does_not_start_cloud_session(self):
        with (patch("jarvis.__main__.WindowsResourceProbe"),
              patch("jarvis.__main__.select_local_model",
                    side_effect=ProviderError(ProviderProblem.UNAVAILABLE)) as select,
              patch("jarvis.__main__.text_session") as session):
            self.reject("--local-only")
            select.assert_called_once()
            session.assert_not_called()
        # Ordinary cloud launches need not scan any installed model directories.
        with patch("jarvis.__main__.select_local_model") as select:
            self.assertEqual(self.launch()["route"].provider_id, "gemini")
            select.assert_not_called()

    def test_remote_session_cannot_reopen_local_conversation(self):
        with tempfile.TemporaryDirectory() as root, redirect_stdout(io.StringIO()) as out:
            profile = ProfilePaths(Path(root) / "fixture")
            conversation = Memory(profile).create_conversation(datetime.now(timezone.utc), local_only=True)
            route = ModelRoute("gemini", "gemini-3.5-flash-lite", ModelAccess.FREE_REMOTE)
            with (patch("jarvis.__main__.WindowsDevice") as device,
                  patch("jarvis.__main__.brain_decide") as brain):
                self.assertEqual(text_session(profile, perf_counter(), hub=None, route=route,
                                              conversation_id=conversation), 1)
                device.assert_not_called()
                brain.assert_not_called()
            self.assertIn("--local-only", out.getvalue())

    def test_explicit_model_pair_uses_the_catalog_and_rejects_mismatch(self):
        args = self.launch("--provider", "groq", "--model", "openai/gpt-oss-120b")
        self.assertEqual((args["route"].provider_id, args["route"].model_id),
                         ("groq", "openai/gpt-oss-120b"))
        for argv in (("--provider", "groq"), ("--model", "openai/gpt-oss-120b"),
                     ("--provider", "gemini", "--model", "openai/gpt-oss-120b"),
                     ("--provider", "groq", "--model", "openai/gpt-oss-120b", "--task-class", "vision")):
            with self.subTest(argv=argv):
                self.reject(*argv)

    def test_default_and_explicit_gemini_do_not_expand_direct_model_permission(self):
        route = ("--provider", "gemini", "--model", "gemini-3.5-flash-lite")
        self.assertFalse(self.launch(*route)["allow_direct_model"])
        self.assertFalse(self.launch("--task-class", "brain")["allow_direct_model"])
        self.assertTrue(self.launch(*route, "--task-class", "brain")["allow_direct_model"])


class DesktopSessionTests(unittest.TestCase):

    def test_visible_text_surfaces_only_local_match_after_same_window_confirmation(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        for wrong_window in (False, True):
            with self.subTest(wrong_window=wrong_window), tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out:
                desktop = DesktopSession(Mock())
                desktop.root.wm_frame.return_value = "0x40"
                desktop.view = Mock()
                profile = ProfilePaths(Path(tmp) / "fixture")
                memory = Memory(profile)
                conversation = memory.create_conversation(datetime.now(timezone.utc))
                query = "Synthetic line which must stay private"
                target = SimpleNamespace(handle=87)

                def configure(text_origin, voice_origin, *_):
                    desktop._text_origin = text_origin

                def requests():
                    self.assertTrue(desktop._inspect_target("pc.find_visible_text", query))
                    yield desktop._requests.get_nowait()
                    native.find_visible_text.assert_not_called()
                    desktop._consume(*desktop._events.get_nowait())
                    self.assertTrue(desktop._confirm_target())
                    item = desktop._requests.get_nowait()
                    yield item
                    yield item

                desktop.configure = configure
                desktop.requests = requests
                with (patch("jarvis.__main__.WindowsDevice") as device,
                      patch("jarvis.__main__.brain_decide") as brain):
                    native = device.return_value
                    native.wait_for_desktop_handoff.side_effect = (
                        SimpleNamespace(identity=target, title="Owned fixture"),
                        OSError("wrong target") if wrong_window else SimpleNamespace(identity=target))
                    native.find_visible_text.return_value = "ocr"
                    self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=desktop,
                                                  conversation_id=conversation), 0)
                    brain.assert_not_called()
                    self.assertEqual(native.find_visible_text.call_count, int(not wrong_window))
                    if not wrong_window:
                        self.assertEqual(native.find_visible_text.call_args.args, (target, query))
                self.assertFalse(memory.history(conversation))
                self.assertNotIn(query, out.getvalue())
                statuses = []
                while not desktop._events.empty():
                    kind, value = desktop._events.get_nowait()
                    if kind == "request_status":
                        statuses.append(value)
                self.assertEqual(any("OCR" in status for status in statuses), not wrong_window)

    def test_screen_target_uses_one_typed_effect_and_keeps_private_values_local(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        cases = ((operation, scenario) for operation in (FOREGROUND_SELECT, MENU_EXPAND, FOREGROUND_FORM)
                 for scenario in ("confirmed", "cancelled_in_admission", "wrong_window"))
        for operation, scenario in cases:
            with self.subTest(operation=operation, scenario=scenario), tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out:
                desktop = DesktopSession(Mock())
                desktop.root.wm_frame.return_value = "0x40"
                desktop.view = Mock()
                form = operation == FOREGROUND_FORM
                label = ("Synthetic Address", "Synthetic City") if form else "Synthetic private list label"
                private_values = ("Synthetic private address", "Synthetic private city") if form else ()
                profile = ProfilePaths(Path(tmp) / "fixture")
                memory = Memory(profile)
                conversation = memory.create_conversation(datetime.now(timezone.utc))
                native_effects = []

                def configure(text_origin, voice_origin, *_):
                    desktop._text_origin = text_origin

                def requests():
                    self.assertTrue(desktop._inspect_target(operation, label, private_values))
                    yield desktop._requests.get_nowait()
                    self.assertFalse(native_effects)
                    desktop._consume(*desktop._events.get_nowait())
                    self.assertTrue(desktop._confirm_target())
                    self.assertFalse(desktop._confirm_target())
                    item = desktop._requests.get_nowait()
                    yield item
                    yield item

                desktop.configure = configure
                desktop.requests = requests
                desktop.after_render = lambda callback: callback()
                with (patch("jarvis.__main__.WindowsDevice") as device,
                      patch("jarvis.__main__.brain_decide") as brain):
                    native = device.return_value
                    target = SimpleNamespace(handle=87)
                    observe = {FOREGROUND_SELECT: native.observe_search_result,
                               MENU_EXPAND: native.observe_named_menu,
                               FOREGROUND_FORM: native.observe_named_form}[operation]
                    observe.return_value = ("short_lived_binding", "second_binding") if form else "short_lived_binding"
                    other_window = OSError("different") if scenario == "wrong_window" else None
                    native.wait_for_desktop_handoff.side_effect = (
                        SimpleNamespace(identity=target, title="Private synthetic window"), other_window)

                    def select(binding, *values, admit):
                        self.assertEqual(binding, ("short_lived_binding", "second_binding") if form
                                         else "short_lived_binding")
                        self.assertEqual(values, (private_values,) if form else ())
                        if scenario == "cancelled_in_admission":
                            desktop._target_stop.set()
                        if admit("native target"):
                            native_effects.append(binding)
                            return "native target"
                        return False

                    effect = {FOREGROUND_SELECT: native.select_foreground_item,
                              MENU_EXPAND: native.expand_foreground_menu,
                              FOREGROUND_FORM: native.write_foreground_form}[operation]
                    effect.side_effect = select
                    self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=desktop,
                                                  conversation_id=conversation), 0)
                    brain.assert_not_called()
                    observe.assert_called_once_with(target, label)
                    self.assertEqual(native.wait_for_desktop_handoff.call_args_list[0].kwargs,
                                     {"explorer_only": operation == FOREGROUND_SELECT})
                self.assertEqual(len(native_effects), int(scenario == "confirmed"))
                (turn,) = memory.history(conversation)
                self.assertIs(turn.request.source, RequestSource.UI)
                for private in (*(label if form else (label,)), *private_values,
                                "short_lived_binding", "second_binding", "Private synthetic window"):
                    self.assertNotIn(private, repr(turn) + out.getvalue())

    def test_written_public_read_requires_exact_url_and_keeps_excerpt_local(self):
        from unittest.mock import Mock

        url = "https://www.iana.org/help/example-domains"
        key = "web.read_public_page"
        quote = "Synthetic page text is local only."
        route = ModelRoute("fixture", "local-test", ModelAccess.LOCAL)
        label = "Reserved Domains"
        link_key = "web.find_public_link"
        follow_key = "web.read_public_link"
        target = "https://www.iana.org/domains/reserved"
        request = f'Find link "{label}" on {url}'
        cases = (
            (key, "Read " + url, url, None, quote, True),
            (key, "Read https://www.w3.org/Consortium/", "https://www.w3.org/Consortium/", None, quote, True),
            (key, "Read https://127.0.0.1/read", "https://127.0.0.1/read", None, quote, False),
            (key, "Read https://router.local/read", "https://router.local/read", None, quote, False),
            (key, "Read this page.", url, None, quote, False),
            (key, "Read " + url + "?token=fixture", url, None, quote, False),
            (key, "Read " + url, "https://other.invalid/", None, quote, False),
            (key, "Read " + url, url, None, OSError("fixture error"), True),
            (link_key, request, url, label, target, True),
            (link_key, request, url, "Other Link", target, False),
            (link_key, request.replace('"', ''), url, label, target, False),
            (link_key, request, "https://www.w3.org/about/", label, target, False),
            (link_key, request, url, label, ValueError("ambiguous"), True),
            (follow_key, request.replace("Find", "Read"), url, label, (target, quote), True),
            (follow_key, request, url, label, ("https://www.w3.org/about/", quote), True),
            (follow_key, request, url, "Invented", (target, quote), False),
        )
        for capability, request_text, proposed_url, proposed_label, response, called in cases:
            secret_output = quote if proposed_label is None else target
            with self.subTest(request_text=request_text, proposed_url=proposed_url, response=response), \
                    tempfile.TemporaryDirectory() as root, redirect_stdout(io.StringIO()) as out:
                profile = ProfilePaths(Path(root) / "fixture")
                desktop = DesktopSession(Mock())
                desktop.view = Mock()
                memory = Memory(profile)
                conversation = memory.create_conversation(datetime.now(timezone.utc))
                calls = []

                class Model:
                    async def generate(self, route, call, *, credential):
                        calls.append("\n".join(part.text for part in call.messages))
                        decision = dict(kind="task", intent=request_text, relation="new", task_shape="direct",
                                        domain_id="web", expert_id="web", references=[], missing_fields=[],
                                        memory_question=False, reply="Do not use model text as evidence",
                                        action=dict(capability_id=capability, arguments=(
                                            [dict(name="label", value=proposed_label)] if proposed_label is not None else []
                                        ) + [dict(name="url", value=proposed_url)]))
                        return ModelReply(route.model_id, json.dumps(dict(
                            schema_version=1, kind="brain_decision", payload=decision)))

                def configure(text_origin, *_):
                    desktop._text_origin = text_origin

                def requests():
                    self.assertTrue(desktop._submit(request_text))
                    yield desktop._requests.get_nowait()

                desktop.configure = configure
                desktop.requests = requests
                hub = ProviderHub((ProviderBinding(route, Model(), (ModelClass.BRAIN,)),))
                from contextlib import contextmanager
                from jarvis.web import browser_session
                read = Mock(side_effect=response) if isinstance(response, Exception) else Mock(return_value=response)

                @contextmanager
                def snapshot(source):
                    self.assertEqual(source, url)
                    yield type("Snapshot", (), {"public_link": read})()

                if capability == follow_key:
                    mock = patch.object(browser_session, "_read_linked_excerpt", new=read)
                elif proposed_label is None:
                    mock = patch.object(browser_session, "_read_public_excerpt", new=read)
                else:
                    mock = patch.object(browser_session, "_open_public_snapshot", side_effect=snapshot)
                with mock:
                    self.assertEqual(text_session(profile, perf_counter(), hub=hub, desktop=desktop,
                                                  route=route, conversation_id=conversation), 0)
                self.assertEqual(read.call_count, int(called))
                if called:
                    if capability == follow_key:
                        read.assert_called_once_with(proposed_url, proposed_label)
                    else:
                        read.assert_called_once_with(proposed_label if proposed_label is not None else proposed_url)
                self.assertEqual(len(calls), 1)
                observed = []
                while not desktop._events.empty():
                    kind, value = desktop._events.get_nowait()
                    if kind == "reply":
                        observed.append(value)
                if capability == follow_key:
                    self.assertEqual(any(quote in value and target in value and url not in value
                                         for value in observed), called and response == (target, quote))
                    self.assertFalse(any("https://www.w3.org/about/" in value for value in observed))
                else:
                    self.assertEqual(any(secret_output in value and proposed_url in value for value in observed),
                                     called and response == secret_output)
                private_context = repr(memory.history(conversation)) + out.getvalue() + calls[0]
                self.assertNotIn(quote, private_context)
                self.assertNotIn(target, private_context)


    def test_public_search_requires_exact_user_query_and_keeps_results_local(self):
        from unittest.mock import Mock

        site = "https://tr.wikipedia.org/"
        target = site + "wiki/Ankara"
        result = '[["Ankara","Ankara",77658]]'
        question = f'Search {site} for "Ankara".'
        route = ModelRoute("fixture", "local-test", ModelAccess.LOCAL)
        for request_text, url, query, returned, accepted, shown in (
            (question, site, "Ankara", result, True, True),
            (question, site, "Izmir", result, False, False),
            ('Search for "Ankara".', site, "Ankara", result, False, False),
            (question, "https://en.wikipedia.org/", "Ankara", result, False, False),
            (question, site, "Ankara", '[["Ankara","Special:Random",77658]]', True, False),
            (question, site, "Ankara", '[]', True, False),
        ):
            with (self.subTest(url=url, query=query, returned=returned),
                  tempfile.TemporaryDirectory() as root, redirect_stdout(io.StringIO()) as out):
                profile = ProfilePaths(Path(root) / "fixture")
                desktop = DesktopSession(Mock())
                desktop.view = Mock()
                memory = Memory(profile)
                conversation = memory.create_conversation(datetime.now(timezone.utc))
                calls = []

                class Model:
                    async def generate(self, route, call, *, credential):
                        calls.append(repr(call.messages))
                        payload = dict(kind="task", intent=request_text, relation="new", task_shape="direct",
                                       domain_id="web", expert_id="web", references=[], missing_fields=[],
                                       memory_question=False, reply="fixture",
                                       action=dict(capability_id="web.search_turkish_wikipedia", arguments=[
                                           dict(name="query", value=query), dict(name="url", value=url)]))
                        return ModelReply(route.model_id, json.dumps(dict(
                            schema_version=1, kind="brain_decision", payload=payload)))

                def configure(text_origin, *_):
                    desktop._text_origin = text_origin

                def requests():
                    self.assertTrue(desktop._submit(request_text))
                    yield desktop._requests.get_nowait()

                desktop.configure = configure
                desktop.requests = requests
                hub = ProviderHub((ProviderBinding(route, Model(), (ModelClass.BRAIN,)),))
                with patch("jarvis.web.browser_session._search_turkish_wikipedia", return_value=returned) as search:
                    self.assertEqual(text_session(profile, perf_counter(), hub=hub, desktop=desktop,
                                                  route=route, conversation_id=conversation), 0)
                self.assertEqual(search.call_count, int(accepted))
                if accepted:
                    search.assert_called_once_with(query)
                replies = []
                while not desktop._events.empty():
                    kind, value = desktop._events.get_nowait()
                    if kind == "reply":
                        replies.append(value)
                self.assertEqual(any(target in value for value in replies), shown)
                self.assertEqual(len(calls), 1)
                self.assertNotIn(target, repr(memory.history(conversation)) + out.getvalue() + calls[0])


    def test_public_search_choice_only_reads_one_current_bound_result(self):
        from unittest.mock import Mock

        site="https://tr.wikipedia.org/"
        target=site+"wiki/Ankara"
        calls=[]
        entries=[
            (f'{site} sitesinde "Ankara" ara.', "web.search_turkish_wikipedia",
             [dict(name="url",value=site),dict(name="query",value="Ankara")]),
            ('Sonuclar arasindan "Olmayan Sonuc" sayfasini oku.',"web.read_turkish_wikipedia_result",
             [dict(name="title",value="Olmayan Sonuc")]),
            ('Sonuclar arasindan "Ankara" sayfasini oku.',"web.read_turkish_wikipedia_result",
             [dict(name="title",value="Ankara")]),
            ('Sonuclar arasindan "Ankara" sayfasini tekrar oku.',"web.read_turkish_wikipedia_result",
             [dict(name="title",value="Ankara")]),
        ]
        route=ModelRoute("fixture","local-test",ModelAccess.LOCAL)
        class Model:
            async def generate(self,route,call,*,credential):
                request,key,args=entries[len(calls)]
                calls.append(repr(call.messages))
                payload=dict(kind="task",intent=request,relation="new",task_shape="direct",domain_id="web",
                             expert_id="web",references=[],missing_fields=[],memory_question=False,reply="fixture",
                             action=dict(capability_id=key,arguments=args))
                return ModelReply(route.model_id,json.dumps(dict(schema_version=1,kind="brain_decision",payload=payload)))
        with tempfile.TemporaryDirectory() as root:
            profile=ProfilePaths(Path(root)/"fixture")
            memory=Memory(profile)
            conversation=memory.create_conversation(datetime.now(timezone.utc))
            desktop=DesktopSession(Mock())
            desktop.view=Mock()
            def config(origin,*_):
                desktop._text_origin=origin
            def requests():
                for text,*_ in entries:
                    desktop._busy=False
                    self.assertTrue(desktop._submit(text))
                    yield desktop._requests.get_nowait()
            desktop.configure,desktop.requests=config,requests
            hub=ProviderHub((ProviderBinding(route,Model(),(ModelClass.BRAIN,)),))
            pages = {"pages":[{"id":77658,"key":"Ankara","title":"Ankara"}]}
            extract = {"query":{"pages":[{"pageid":77658,"ns":0,"title":"Ankara","extract":"Public fixture."}]}}
            with redirect_stdout(io.StringIO()) as out, patch("jarvis.web.browser_session._wiki_json",
                                                              side_effect=(pages, extract)) as fetch:
                self.assertEqual(text_session(profile, perf_counter(), hub=hub, desktop=desktop, route=route,
                                              conversation_id=conversation), 0)
                self.assertEqual(fetch.call_count, 2)
                self.assertIn("pageids=77658", fetch.call_args.args[0])
            replies=[]
            while not desktop._events.empty():
                kind,value=desktop._events.get_nowait()
                if kind=="reply":
                    replies.append(value)
            self.assertEqual(sum(target in value for value in replies), 2)
            self.assertEqual(sum("Kaynak: " + target in value for value in replies), 1)
            self.assertEqual(len(calls),4)
            self.assertNotIn(target, repr(memory.history(conversation)) + out.getvalue() + "".join(calls))

    def test_offline_form_fill_uses_core_intent_and_rejects_changed_value(self):
        from contextlib import contextmanager
        from unittest.mock import Mock

        source = "https://www.iana.org/help/example-domains"
        text = f'{source} fill offline "demo" "Search" "Ankara".'
        route = ModelRoute("fixture", "local-test", ModelAccess.LOCAL)
        for proposed, closed, verified in (("Ankara", False, True), ("Izmir", False, False),
                                          ("Ankara", True, False)):
            with (self.subTest(proposed=proposed, closed=closed),
                  tempfile.TemporaryDirectory() as root, redirect_stdout(io.StringIO())):
                profile = ProfilePaths(Path(root) / "fixture")
                desktop = DesktopSession(Mock())
                desktop.view = Mock()
                desktop.local_effect_allowed = lambda: not closed
                changes = []

                class Model:
                    async def generate(self, route, call, *, credential):
                        payload = dict(kind="task", intent=text, relation="new", task_shape="direct",
                                       domain_id="web", expert_id="web", references=[], missing_fields=[],
                                       memory_question=False, reply="fixture",
                                       action=dict(capability_id="web.fill_offline_public_form", arguments=[
                                           dict(name=name, value=value) for name, value in (
                                               ("url", source), ("form", "demo"), ("label", "Search"), ("text", proposed))]))
                        return ModelReply(route.model_id, json.dumps(dict(
                            schema_version=1, kind="brain_decision", payload=payload)))

                class Page:
                    def fill_public_form(self, form, label, value, admit):
                        if not admit("observed_native_target"):
                            raise ValueError("closed")
                        changes.append((form, label, value))
                        self.assert_no_second_effect(admit)
                        return True

                    @staticmethod
                    def assert_no_second_effect(admit):
                        if admit("second_target"):
                            raise AssertionError("second effect admitted for the same attempt")

                @contextmanager
                def snapshot(url):
                    self.assertEqual(url, source)
                    yield Page()

                def configure(origin, *_):
                    desktop._text_origin = origin

                def requests():
                    self.assertTrue(desktop._submit(text))
                    yield desktop._requests.get_nowait()

                desktop.configure, desktop.requests = configure, requests
                hub = ProviderHub((ProviderBinding(route, Model(), (ModelClass.BRAIN,)),))
                with patch("jarvis.web.browser_session._open_public_snapshot", side_effect=snapshot) as opened:
                    self.assertEqual(text_session(profile, perf_counter(), hub=hub, desktop=desktop, route=route), 0)
                self.assertEqual(opened.call_count, int(proposed == "Ankara"))
                self.assertEqual(changes, [("demo", "Search", "Ankara")] if verified else [])
                replies, acknowledgements = [], []
                while not desktop._events.empty():
                    kind, value = desktop._events.get_nowait()
                    if kind == "reply":
                        replies.append(getattr(value, "text", value))
                        if hasattr(value, "after_render"):
                            acknowledgements.append(value.after_render)
                if verified:
                    goals = GoalCore(profile)
                    self.assertEqual(len(goals.pending_results()), 1)
                    self.assertEqual(len(acknowledgements), 1)
                    acknowledgements[0]()
                    self.assertEqual(goals.pending_results(), ())
                self.assertEqual(any("dolduruldu" in reply for reply in replies), verified)


    def test_written_tab_read_uses_only_explicit_selected_public_url(self):
        from unittest.mock import Mock

        first="https://www.iana.org/help/example-domains"
        second="https://www.iana.org/help/abuse-answers"
        cases=[
            (first,second,second,f'Open {first} and "{second}"; read the quoted tab.',True),
            (first,second,first,f'Open {first} and "{second}"; read the quoted tab.',False),
            (first,second,second,f'Open "{first}" and "{second}"; read a tab.',False),
        ]
        route=ModelRoute("fixture","local-test",ModelAccess.LOCAL)
        for a,b,choice,request,accepted in cases:
            calls=[]
            class Model:
                async def generate(self,route,call,*,credential):
                    calls.append(repr(call.messages))
                    payload=dict(kind="task",intent=request,relation="new",task_shape="direct",domain_id="web",
                                 expert_id="web",references=[],missing_fields=[],memory_question=False,reply="fixture",
                                 action=dict(capability_id="web.read_selected_public_tab",arguments=[
                                     dict(name="first",value=a),dict(name="second",value=b),dict(name="selected",value=choice)]))
                    return ModelReply(route.model_id,json.dumps(dict(schema_version=1,kind="brain_decision",payload=payload)))
            with tempfile.TemporaryDirectory() as root:
                profile=ProfilePaths(Path(root)/"fixture")
                memory=Memory(profile)
                conversation=memory.create_conversation(datetime.now(timezone.utc))
                desktop=DesktopSession(Mock())
                desktop.view=Mock()
                def config(origin,*_):
                    desktop._text_origin=origin
                def requests():
                    self.assertTrue(desktop._submit(request))
                    yield desktop._requests.get_nowait()
                desktop.configure,desktop.requests=config,requests
                hub=ProviderHub((ProviderBinding(route,Model(),(ModelClass.BRAIN,)),))
                with redirect_stdout(io.StringIO()) as output, patch("jarvis.web.browser_session._read_public_tab", return_value="Selected public excerpt.") as read:
                    self.assertEqual(text_session(profile, perf_counter(), hub=hub, desktop=desktop,
                                                  route=route, conversation_id=conversation), 0)
                    self.assertEqual(read.call_count, int(accepted))
                    if accepted:
                        read.assert_called_once_with(first, second, second)
                replies=[]
                while not desktop._events.empty():
                    kind,value=desktop._events.get_nowait()
                    if kind=="reply":
                        replies.append(value)
                self.assertEqual(any("Kaynak: " + second in message and first not in message
                                     for message in replies), accepted)
                self.assertFalse(any("Kaynak: " + first in message for message in replies))
                self.assertEqual(len(calls), 1)
                self.assertNotIn("Selected public excerpt.", repr(memory.history(conversation)) + output.getvalue() + calls[0])

    def test_written_youtube_identity_rejects_an_unrequested_video_and_never_plays(self):
        from unittest.mock import Mock

        source = "https://youtu.be/M7lc1UVf-VE"
        title = "Public video title"
        route = ModelRoute("fixture", "local-test", ModelAccess.LOCAL)
        for proposed in (source, "https://youtu.be/dQw4w9WgXcQ"):
            with (self.subTest(proposed=proposed),
                  tempfile.TemporaryDirectory() as root, redirect_stdout(io.StringIO()) as output):
                text = "Identify the video " + source
                profile = ProfilePaths(Path(root) / "fixture")
                desktop = DesktopSession(Mock())
                desktop.view = Mock()
                memory = Memory(profile)
                conversation = memory.create_conversation(datetime.now(timezone.utc))
                calls = []

                class Model:
                    async def generate(self, route, call, *, credential):
                        calls.append(repr(call.messages))
                        payload = dict(kind="task", intent=text, relation="new", task_shape="direct",
                                       domain_id="web", expert_id="web", references=[], missing_fields=[],
                                       memory_question=False, reply="fixture",
                                       action=dict(capability_id="web.identify_youtube_video", arguments=[
                                           dict(name="url", value=proposed)]))
                        return ModelReply(route.model_id, json.dumps(dict(
                            schema_version=1, kind="brain_decision", payload=payload)))

                def configure(origin, *_):
                    desktop._text_origin = origin

                def requests():
                    self.assertTrue(desktop._submit(text))
                    yield desktop._requests.get_nowait()

                desktop.configure, desktop.requests = configure, requests
                hub = ProviderHub((ProviderBinding(route, Model(), (ModelClass.BRAIN,)),))
                with (patch("jarvis.web.browser_session._read_youtube_identity", return_value=title) as read,
                      patch("jarvis.web.browser_session.open_isolated_browser") as browser):
                    self.assertEqual(text_session(profile, perf_counter(), hub=hub, desktop=desktop,
                                                  route=route, conversation_id=conversation), 0)
                self.assertEqual(read.call_count, int(proposed == source))
                browser.assert_not_called()
                replies = []
                while not desktop._events.empty():
                    kind, value = desktop._events.get_nowait()
                    if kind == "reply":
                        replies.append(value)
                self.assertEqual(any(title in value and "https://www.youtube.com/watch?v=M7lc1UVf-VE" in value
                                     for value in replies), proposed == source)
                self.assertEqual(len(calls), 1)
                self.assertNotIn(title, repr(memory.history(conversation)) + output.getvalue() + calls[0])


    def test_youtube_window_requires_one_core_admission_and_closes_with_session(self):
        from unittest.mock import Mock

        source = "https://youtu.be/M7lc1UVf-VE"
        target = "https://www.youtube.com/watch?v=M7lc1UVf-VE"
        route = ModelRoute("fixture", "local-test", ModelAccess.LOCAL)
        for proposed, approved, returned in ((source, True, True), (source, True, None),
                                             (source, False, True),
                                             ("https://youtu.be/dQw4w9WgXcQ", True, True)):
            admitted = proposed == source and approved
            with (self.subTest(proposed=proposed, approved=approved, returned=returned),
                  tempfile.TemporaryDirectory() as root, redirect_stdout(io.StringIO())):
                text = "Open the video page " + source
                profile = ProfilePaths(Path(root) / "fixture")
                desktop = DesktopSession(Mock())
                desktop.view = Mock()
                desktop.confirm_youtube_effect = Mock(return_value=approved)
                called = []

                class Model:
                    async def generate(self, route, call, *, credential):
                        payload = dict(kind="task", intent=text, relation="new", task_shape="direct",
                                       domain_id="web", expert_id="web", references=[], missing_fields=[],
                                       memory_question=False, reply="fixture",
                                       action=dict(capability_id="web.open_youtube_window", arguments=[
                                           dict(name="url", value=proposed)]))
                        return ModelReply(route.model_id, json.dumps(dict(
                            schema_version=1, kind="brain_decision", payload=payload)))

                def configure(origin, *_):
                    desktop._text_origin = origin

                def requests():
                    self.assertTrue(desktop._submit(text))
                    yield desktop._requests.get_nowait()

                def show(url, admit):
                    called.append(url)
                    if not admit(target) or admit(target):
                        return None
                    return returned

                desktop.configure, desktop.requests = configure, requests
                hub = ProviderHub((ProviderBinding(route, Model(), (ModelClass.BRAIN,)),))
                with patch("jarvis.web.browser_session.OwnedYouTubeWindow") as player:
                    player.return_value.show.side_effect = show
                    self.assertEqual(text_session(profile, perf_counter(), hub=hub, desktop=desktop, route=route), 0)
                    self.assertEqual(player.return_value.close.call_count, int(admitted))
                if proposed == source:
                    desktop.confirm_youtube_effect.assert_called_once_with(source, "open")
                else:
                    desktop.confirm_youtube_effect.assert_not_called()
                self.assertEqual(called, [source] if admitted else [])
                replies = []
                while not desktop._events.empty():
                    kind, value = desktop._events.get_nowait()
                    if kind == "reply":
                        replies.append(getattr(value, "text", value))
                self.assertEqual(any("YouTube" in reply and "Oynatma" in reply for reply in replies),
                                 admitted and returned is True)


    def test_youtube_confirmation_displays_exact_operation_and_url_and_defaults_to_no(self):
        from concurrent.futures import Future
        from unittest.mock import Mock

        url = "https://youtu.be/M7lc1UVf-VE"
        desktop = DesktopSession(Mock())
        decision = desktop._confirmation = Future()

        def open_dialog(code, message):
            desktop._consume(code, (message, decision))
            return decision.result()

        with (patch.object(desktop, "_request_confirmation", side_effect=open_dialog),
              patch("tkinter.messagebox.askyesno", return_value=False) as dialog):
            for operation, target, query, label in (
                    ("pause", url, None, "Duraklat"),
                    ("open", url, None, "Video sayfasını aç"),
                    ("search", "https://www.youtube.com/", "YouTube Developers", "YouTube’da ara")):
                desktop._confirmation = Future()
                decision = desktop._confirmation
                kwargs = {"query": query} if query is not None else {}
                self.assertFalse(desktop.confirm_youtube_effect(target, operation, **kwargs))
                self.assertEqual(dialog.call_args.kwargs["default"], "no")
                self.assertIn(label, dialog.call_args.args[1])
                self.assertIn(target, dialog.call_args.args[1])
                if query is not None:
                    self.assertIn(query, dialog.call_args.args[1])

    def test_youtube_media_and_search_use_core_once_per_native_operation(self):
        from unittest.mock import Mock

        url = "https://youtu.be/M7lc1UVf-VE"
        site = "https://www.youtube.com/"
        cases = (
            ("web.control_youtube_video", f"Play {url}", {"url": url, "operation": "play"}, True, True),
            ("web.control_youtube_video", f"Play {url}",
             {"url": "https://youtu.be/dQw4w9WgXcQ", "operation": "play"}, True, False),
            ("web.control_youtube_video", f"Pause {url}", {"url": url, "operation": "pause"}, False, False),
            ("web.control_youtube_video", f"Pause {url}", {"url": url, "operation": "pause"}, True, True),
            ("web.control_youtube_video", f"Seek forward {url}", {"url": url, "operation": "forward"}, True, True),
            ("web.open_youtube_search", f'Search {site} for "YouTube Developers"',
             {"url": site, "query": "YouTube Developers"}, True, True),
            ("web.open_youtube_search", f'Search {site} for "YouTube Developers"',
             {"url": site, "query": "YouTube Developers"}, False, False),
            ("web.open_youtube_search", f'Search {site} for "YouTube Developers"',
             {"url": site, "query": "Invented"}, False, False),
        )
        route = ModelRoute("fixture", "local-test", ModelAccess.LOCAL)
        for key, request_text, args, approved, expected in cases:
            with (self.subTest(key=key, approved=approved, expected=expected),
                  tempfile.TemporaryDirectory() as root, redirect_stdout(io.StringIO()) as out):
                desktop = DesktopSession(Mock())
                desktop.view = Mock()
                desktop.confirm_youtube_effect = Mock(return_value=approved)
                profile = ProfilePaths(Path(root) / "fixture")
                admissions = []

                class Model:
                    async def generate(self, route, call, *, credential):
                        payload = dict(kind="task", intent=request_text, relation="new", task_shape="direct",
                                       domain_id="web", expert_id="web", references=[], missing_fields=[],
                                       memory_question=False, reply="fixture",
                                       action=dict(capability_id=key, arguments=[
                                           dict(name=name, value=value) for name, value in args.items()]))
                        return ModelReply(route.model_id, json.dumps(dict(
                            schema_version=1, kind="brain_decision", payload=payload)))

                def configure(origin, *_):
                    desktop._text_origin = origin

                def requests():
                    self.assertTrue(desktop._submit(request_text))
                    yield desktop._requests.get_nowait()

                def guarded(*items):
                    admit = items[-1]
                    self.assertTrue(admit("exact_test_target"))
                    self.assertFalse(admit("second_test_target"))
                    admissions.append(items[:-1])
                    return True

                desktop.configure, desktop.requests = configure, requests
                hub = ProviderHub((ProviderBinding(route, Model(), (ModelClass.BRAIN,)),))
                with patch("jarvis.web.browser_session.OwnedYouTubeWindow") as youtube:
                    youtube.return_value.control.side_effect = guarded
                    youtube.return_value.search.side_effect = guarded
                    self.assertEqual(text_session(profile, perf_counter(), hub=hub, desktop=desktop, route=route), 0)
                    youtube.return_value.show.assert_not_called()
                    self.assertEqual(youtube.return_value.close.call_count, int(expected))
                is_media = key.endswith("control_youtube_video")
                if is_media and args["url"] == url:
                    desktop.confirm_youtube_effect.assert_called_once_with(url, args["operation"])
                elif key == "web.open_youtube_search" and args["query"] == "YouTube Developers":
                    desktop.confirm_youtube_effect.assert_called_once_with(site, "search", query=args["query"])
                else:
                    desktop.confirm_youtube_effect.assert_not_called()
                expected_args = (url, args["operation"]) if is_media else ("YouTube Developers",)
                self.assertEqual(admissions, [expected_args] if expected else [])
                replies, acknowledgements = [], []
                while not desktop._events.empty():
                    kind, value = desktop._events.get_nowait()
                    if kind == "reply":
                        replies.append(getattr(value, "text", value))
                        if hasattr(value, "after_render"):
                            acknowledgements.append(value.after_render)
                self.assertEqual(any("Video oynuyor." in reply or "Video duraklat" in reply
                                     or "Video 5 saniye ileri" in reply or "Hiçbir video" in reply for reply in replies),
                                 expected)
                if expected:
                    goals = GoalCore(profile)
                    self.assertEqual(len(goals.pending_results()), 1)
                    self.assertEqual(len(acknowledgements), 1)
                    acknowledgements[0]()
                    self.assertEqual(goals.pending_results(), ())
                self.assertNotIn("exact_test_target", out.getvalue())


    def test_written_research_reads_only_two_user_sources_and_keeps_evidence_local(self):
        from unittest.mock import Mock
        from jarvis.web.web_evidence import PageObservation

        first = "https://www.iana.org/help/example-domains"
        second = "https://www.rfc-editor.org/rfc/rfc2606.txt"
        topic = "example.com"
        title = "Synthetic evidence: example.com is reserved."
        text = f'Compare {first} and {second} for "{topic}".'
        route = ModelRoute("fixture", "local-test", ModelAccess.LOCAL)
        for proposed in (second, "https://www.w3.org/about/"):
            with (self.subTest(proposed=proposed),
                  tempfile.TemporaryDirectory() as root, redirect_stdout(io.StringIO()) as output):
                profile = ProfilePaths(Path(root) / "fixture")
                memory = Memory(profile)
                conv = memory.create_conversation(datetime.now(timezone.utc))
                desktop = DesktopSession(Mock())
                desktop.view = Mock()
                calls = []

                class Model:
                    async def generate(self, route, call, *, credential):
                        calls.append(repr(call.messages))
                        payload = dict(kind="task", intent=text, relation="new", task_shape="direct",
                                       domain_id="web", expert_id="web", references=[], missing_fields=[],
                                       memory_question=False, reply="fixture",
                                       action=dict(capability_id="web.compare_public_sources", arguments=[
                                           dict(name="first", value=first), dict(name="second", value=proposed),
                                           dict(name="topic", value=topic)]))
                        return ModelReply(route.model_id, json.dumps(dict(
                            schema_version=1, kind="brain_decision", payload=payload)))

                def configure(origin, *_):
                    desktop._text_origin = origin

                def requests():
                    self.assertTrue(desktop._submit(text))
                    yield desktop._requests.get_nowait()

                def read(url):
                    if url == second:
                        raise ValueError("unavailable")
                    return PageObservation(url, "fixture", datetime.now(timezone.utc), title)

                desktop.configure, desktop.requests = configure, requests
                hub = ProviderHub((ProviderBinding(route, Model(), (ModelClass.BRAIN,)),))
                with patch("jarvis.web.browser_session._read_research_observation", side_effect=read) as fetch:
                    self.assertEqual(text_session(profile, perf_counter(), hub=hub, desktop=desktop,
                                                  route=route, conversation_id=conv), 0)
                self.assertEqual(fetch.call_count, 2 if proposed == second else 0)
                replies = []
                while not desktop._events.empty():
                    kind, value = desktop._events.get_nowait()
                    if kind == "reply":
                        replies.append(value)
                self.assertEqual(any("1/2" in reply and "eksik" in reply for reply in replies), proposed == second)
                self.assertEqual(len(calls), 1)
                self.assertNotIn("Synthetic evidence", repr(memory.history(conv)) + output.getvalue() + calls[0])


    def test_written_research_can_show_only_a_local_evidence_bound_suggestion(self):
        from unittest.mock import Mock
        from jarvis.web.web_evidence import PageObservation

        first = "https://www.iana.org/help/example-domains"
        second = "https://www.rfc-editor.org/rfc/rfc2606.txt"
        topic = "example.com"
        quotes = ("At noon example.com was reachable.", "At noon example.com could not be reached.")
        text = f'Compare {first} and {second} for "{topic}".'
        route = ModelRoute("fixture", "local-test", ModelAccess.LOCAL)
        for verdict in ("possible_conflict", "fabricated"):
            with (self.subTest(verdict=verdict),
                  tempfile.TemporaryDirectory() as root, redirect_stdout(io.StringIO()) as output):
                profile = ProfilePaths(Path(root) / "fixture")
                memory = Memory(profile)
                conv = memory.create_conversation(datetime.now(timezone.utc))
                desktop = DesktopSession(Mock())
                desktop.view = Mock()
                calls = []

                class Model:
                    async def generate(self, route, call, *, credential):
                        calls.append(call)
                        if call.task_class is ModelClass.RESEARCH:
                            reported = quotes if verdict == "possible_conflict" else (quotes[0], "fabricated")
                            return ModelReply(route.model_id, json.dumps(dict(
                                verdict="possible_conflict", quotes=reported)))
                        payload = dict(kind="task", intent=text, relation="new", task_shape="direct",
                                       domain_id="web", expert_id="web", references=[], missing_fields=[],
                                       memory_question=False, reply="fixture",
                                       action=dict(capability_id="web.compare_public_sources", arguments=[
                                           dict(name="first", value=first), dict(name="second", value=second),
                                           dict(name="topic", value=topic)]))
                        return ModelReply(route.model_id, json.dumps(dict(
                            schema_version=1, kind="brain_decision", payload=payload)))

                def configure(origin, *_):
                    desktop._text_origin = origin

                def requests():
                    self.assertTrue(desktop._submit(text))
                    yield desktop._requests.get_nowait()

                def read(url):
                    return PageObservation(url, "fixture", datetime.now(timezone.utc),
                                           quotes[0 if url == first else 1])

                desktop.configure, desktop.requests = configure, requests
                hub = ProviderHub((ProviderBinding(route, Model(), (ModelClass.BRAIN, ModelClass.RESEARCH)),))
                with patch("jarvis.web.browser_session._read_research_observation", side_effect=read) as fetch:
                    self.assertEqual(text_session(profile, perf_counter(), hub=hub, desktop=desktop,
                                                  route=route, conversation_id=conv), 0)
                self.assertEqual(fetch.call_count, 2)
                replies = []
                while not desktop._events.empty():
                    kind, value = desktop._events.get_nowait()
                    if kind == "reply":
                        replies.append(value)
                self.assertEqual(any("Olas\u0131 \u00e7eli\u015fki" in reply for reply in replies),
                                 verdict == "possible_conflict")
                self.assertEqual([call.task_class for call in calls], [ModelClass.BRAIN, ModelClass.RESEARCH])
                for quote in quotes:
                    self.assertNotIn(quote, repr(memory.history(conv)) + output.getvalue()
                                     + "".join(message.text for message in calls[0].messages))



    def test_written_weighted_analysis_uses_only_user_table(self):
        from unittest.mock import Mock
        from jarvis.web.web_evidence import PageObservation

        capability = "analysis.weighted_compare"
        route = ModelRoute("fixture", "local-test", ModelAccess.LOCAL)
        table = {
            "criteria": [{"name": "cost", "basis": "lower is better", "weight": 3},
                         {"name": "runtime", "basis": "longer is better", "weight": 2}],
            "alternatives": [{"name": "A", "scores": {"cost": 0.7, "runtime": 0.4}},
                             {"name": "B", "scores": {"cost": 0.4, "runtime": 0.9}}],
        }
        urls = ("https://example.com/a", "https://example.org/b")
        evidence = ("Quoted battery evidence 7000.", "Battery testing used room temperature.")
        annotated = ("explain", "forged", "remote", "one_source")
        fetched = ("sources", "missing_source", *annotated)
        for mode in ("valid", "missing", "injected", "bad_source", *fetched):
            with (self.subTest(mode=mode), tempfile.TemporaryDirectory() as root,
                  redirect_stdout(io.StringIO()) as stdout):
                profile = ProfilePaths(Path(root) / "fixture")
                desktop = DesktopSession(Mock())
                desktop.view = Mock()
                memory = Memory(profile)
                conv = memory.create_conversation(datetime.now(timezone.utc))
                body = dict(table)
                if mode in (*fetched, "bad_source"):
                    body["research"] = dict(topic="battery", urls=list(urls if mode != "bad_source"
                                                                      else (urls[0], "https://localhost/")))
                if mode in annotated:
                    body["research"]["explain"] = True
                payload = json.dumps(body)
                if mode == "missing":
                    payload = payload.replace(', "runtime": 0.9', "")
                text = "A ve B'yi bu agirliklarla karsilastir: " + payload
                calls = []

                case = self

                class BrainModel:
                    async def generate(self, route, call, *, credential):
                        calls.append(call)
                        if call.task_class is ModelClass.RESEARCH:
                            data = json.loads(call.messages[-1].text)
                            case.assertEqual(data["sources"], list(evidence))
                            case.assertNotIn("lower is better", call.messages[-1].text)
                            case.assertNotIn("29/50", call.messages[-1].text)
                            first = "Made up 99." if mode == "forged" else evidence[0]
                            return ModelReply(route.model_id, json.dumps({
                                "focus": "different_scope", "quotes": [first, evidence[1]],
                            }))
                        arguments = [] if mode != "injected" else [dict(name="score", value="99")]
                        proposal = dict(kind="task", intent="A ve B", relation="new", task_shape="direct",
                                        domain_id="analysis", expert_id="analysis", references=[], missing_fields=[],
                                        memory_question=False, reply="Model guessed 99",
                                        action=dict(capability_id=capability, arguments=arguments))
                        return ModelReply(route.model_id, json.dumps(dict(
                            schema_version=1, kind="brain_decision", payload=proposal)))

                def configure(origin, *_):
                    desktop._text_origin = origin

                def requests():
                    self.assertTrue(desktop._submit(text))
                    yield desktop._requests.get_nowait()

                desktop.configure, desktop.requests = configure, requests
                selected = (ModelRoute(route.provider_id, route.model_id, ModelAccess.FREE_REMOTE)
                            if mode == "remote" else route)
                if mode == "remote":
                    ProfileSecrets(profile).write(selected.provider_id, "synthetic")
                hub = ProviderHub((ProviderBinding(selected, BrainModel(), (ModelClass.BRAIN, ModelClass.RESEARCH)),))
                def read(url):
                    if url == urls[1] and mode in ("missing_source", "one_source"):
                        raise OSError("offline")
                    return PageObservation(url, url, datetime.now(timezone.utc), evidence[urls.index(url)])
                with patch("jarvis.web.browser_session._read_research_observation", side_effect=read) as fetch:
                    self.assertEqual(text_session(profile, perf_counter(), hub=hub, desktop=desktop,
                                                  route=selected, conversation_id=conv), 0)
                self.assertEqual([call.args[0] for call in fetch.call_args_list],
                                 list(urls) if mode in fetched else [])
                replies = []
                while not desktop._events.empty():
                    kind, value = desktop._events.get_nowait()
                    if kind == "reply":
                        replies.append(value)
                output = "\n".join(replies)
                self.assertEqual("29/50" in output and "3/5" in output,
                                 mode in ("valid", *fetched))
                if mode in fetched:
                    self.assertIn("Quoted battery evidence 7000.", output)
                    self.assertIn("varsay", output.lower())
                    self.assertIn("1/2" if mode in ("missing_source", "one_source") else "2/2", output)
                self.assertNotIn("Quoted battery evidence 7000.", repr(memory.history(conv)) + stdout.getvalue())
                self.assertEqual("Yerel model yorumu (kesin" in output, mode == "explain")
                self.assertEqual("Yerel model yorumu do\u011frulanamad\u0131." in output,
                                 mode in ("forged", "remote", "one_source"))
                self.assertNotIn("Made up 99.", output)
                self.assertEqual(len(calls), 2 if mode in ("injected", "explain", "forged") else 1)
                self.assertNotIn("29/50", repr(memory.history(conv)) + stdout.getvalue())
                self.assertNotIn("Model guessed 99", "\n".join(replies))

    def test_written_prose_analysis_only_offers_a_draft_until_table_is_submitted(self):
        from unittest.mock import Mock

        route = ModelRoute("fixture", "local-test", ModelAccess.LOCAL)
        prose = ("Kavak ile Meseyi karsilastir. Ucret olcutu ucuz olan yuksek, agirligi 3. "
                 "Kavak icin 0,7 ve Mese icin 0,4 yaz.")
        table = {
            "criteria": [{"name": "Ucret", "basis": "ucuz olan yuksek", "weight": 3}],
            "alternatives": [{"name": "Kavak", "scores": {"Ucret": 0.7}},
                             {"name": "Mese", "scores": {"Ucret": 0.4}}],
        }
        for mode in ("draft", "submitted", "bare_yes", "invented", "missing", "swapped_label", "web", "payload"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as root, redirect_stdout(io.StringIO()):
                profile = ProfilePaths(Path(root) / "fixture")
                desktop = DesktopSession(Mock())
                desktop.view = Mock()
                calls = []
                candidate = json.loads(json.dumps(table))
                if mode in ("invented", "missing"):
                    candidate["alternatives"][1]["scores"]["Ucret"] = 0.9 if mode == "invented" else 0.7
                if mode == "swapped_label":
                    candidate["alternatives"][1]["name"] = "Kayin"
                if mode == "web":
                    candidate["research"] = {"urls": ["https://example.com/a", "https://example.org/b"], "topic": "x"}
                body = ("Evet." if mode == "bare_yes"
                        else prose.replace(" ve Mese icin 0,4", "") if mode == "missing"
                        else json.dumps(table) if mode in ("submitted", "payload") else prose)
                args = [] if mode == "submitted" else [{"name": "draft", "value": json.dumps(candidate)}]

                class Model:
                    async def generate(self, route, call, *, credential):
                        calls.append(call)
                        proposal = dict(kind="task", intent="karsilastir", relation="new", task_shape="direct",
                                        domain_id="analysis", expert_id="analysis", references=[], missing_fields=[],
                                        memory_question=False, reply="guvenilmez cevap",
                                        action={"capability_id": "analysis.weighted_compare", "arguments": args})
                        return ModelReply(route.model_id, json.dumps(dict(
                            schema_version=1, kind="brain_decision", payload=proposal)))

                def configure(origin, *_):
                    desktop._text_origin = origin

                def requests():
                    self.assertTrue(desktop._submit(body))
                    yield desktop._requests.get_nowait()

                desktop.configure, desktop.requests = configure, requests
                hub = ProviderHub((ProviderBinding(route, Model(), (ModelClass.BRAIN,)),))
                conv = Memory(profile).create_conversation(datetime.now(timezone.utc))
                with patch("jarvis.analysis.analysis_worker.read_public_research") as fetch:
                    self.assertEqual(text_session(profile, perf_counter(), hub=hub, desktop=desktop,
                                                  route=route, conversation_id=conv), 0)
                    fetch.assert_not_called()
                replies = []
                while not desktop._events.empty():
                    event, value = desktop._events.get_nowait()
                    if event == "reply":
                        replies.append(value)
                output = "\n".join(replies)
                self.assertEqual("Tablo tasla" in output, mode == "draft")
                self.assertEqual("Kavak: (" in output, mode == "submitted")
                self.assertNotIn("guvenilmez cevap", output)
                self.assertEqual(len(calls), 1)
                prompt = calls[0].messages[0].text
                self.assertIn("analysis.weighted_compare | (draft:text?)", prompt)
                self.assertIn('"alternatives":[{"name":"A","scores":', prompt)
                if mode == "draft":
                    self.assertIn('"Mese"', output)
                    self.assertNotIn(" = 7/10", output)

    def test_written_browser_check_verifies_only_an_isolated_blank_page(self):
        from contextlib import contextmanager
        from types import SimpleNamespace
        from unittest.mock import Mock

        key = "web.check_isolated_browser"
        route = ModelRoute("fixture", "local-test", ModelAccess.LOCAL)
        question = "Jarvis'in yalıtılmış çevrimdışı Chrome oturumunu denetle."
        for mode in ("ready", "unavailable", "unexpected_page", "report"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as root, redirect_stdout(io.StringIO()) as out:
                profile = ProfilePaths(Path(root) / "fixture")
                desktop = DesktopSession(Mock())
                desktop.view = Mock()
                calls, leases = [], []

                class Model:
                    async def generate(self, route, call, *, credential):
                        calls.append("\n".join(part.text for part in call.messages))
                        decision = dict(kind="task", intent=question, relation="new", task_shape="direct",
                                        domain_id="web", expert_id="web", references=[], missing_fields=[], memory_question=False,
                                        reply="Model iddiası", action=dict(capability_id=key, arguments=[]))
                        if mode == "report":
                            decision.update(kind="explanation", task_shape=None, domain_id=None,
                                            expert_id=None, action=None)
                        return ModelReply(route.model_id, json.dumps(dict(
                            schema_version=1, kind="brain_decision", payload=decision)))

                @contextmanager
                def browser():
                    leases.append("opened")
                    if mode == "unavailable":
                        raise OSError("synthetic internal path")
                    try:
                        yield SimpleNamespace(document=lambda: SimpleNamespace(
                            url="https://private.invalid" if mode == "unexpected_page" else "about:blank",
                            ready_state="complete"))
                    finally:
                        leases.append("closed")

                def configure(text_origin, *_):
                    desktop._text_origin = text_origin

                def requests():
                    self.assertTrue(desktop._submit(question))
                    item = desktop._requests.get_nowait()
                    yield item
                    yield item

                desktop.configure = configure
                desktop.requests = requests
                hub = ProviderHub((ProviderBinding(route, Model(), (ModelClass.BRAIN,)),))
                with patch("jarvis.web.browser_session.open_isolated_browser", new=browser):
                    self.assertEqual(text_session(profile, perf_counter(), hub=hub,
                                                  desktop=desktop, route=route), 0)
                self.assertEqual(len(calls), 1)
                self.assertIn(key, calls[0])
                self.assertEqual(leases, [] if mode == "report" else ["opened"] if mode == "unavailable"
                                 else ["opened", "closed"])
                self.assertEqual("Çevrimdışı Chrome oturumu doğrulandı ve kapatıldı." in out.getvalue(),
                                 mode == "ready")
                self.assertNotIn("private.invalid", out.getvalue())
                self.assertNotIn("synthetic internal path", out.getvalue())


    def test_written_menu_and_form_wait_for_verified_local_target_and_confirmation(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        cases = (
            ("pc.preview_menu", MENU_EXPAND, "Dosya menüsünü aç.", {"label": "Dosya"}),
            ("pc.preview_form", FOREGROUND_FORM, "Şehir alanına Ankara, Kod alanına 701 yaz.",
             {"label": "Şehir", "text": "Ankara", "second_label": "Kod", "second_text": "701"}),
        )
        for preview, operation, question, fields in cases:
            for mode in ("confirmed", "cancelled", "wrong_window", "invented"):
                with self.subTest(operation=operation, mode=mode), tempfile.TemporaryDirectory() as tmp:
                    desktop = DesktopSession(Mock())
                    desktop.root.wm_frame.return_value = "0x40"
                    desktop.view = Mock()
                    profile = ProfilePaths(Path(tmp) / "fixture")
                    seen = []
                    route = ModelRoute("fixture", "local-test", ModelAccess.LOCAL)
                    target = SimpleNamespace(handle=87)
                    form = operation == FOREGROUND_FORM

                    class ControlledModel:
                        async def generate(self, route, call, *, credential):
                            seen.append("\n".join(part.text for part in call.messages))
                            args = dict(fields)
                            if mode == "invented":
                                args["text" if form else "label"] = "Unmentioned"
                            payload = dict(kind="task", intent=question, relation="new", task_shape="direct",
                                           domain_id="pc", expert_id="pc", memory_question=False,
                                           references=[], missing_fields=[], reply="Do not treat me as a receipt.",
                                           action=dict(capability_id=preview, arguments=[
                                               dict(name=k, value=v) for k, v in args.items()]))
                            return ModelReply(route.model_id, json.dumps(dict(schema_version=1,
                                                                               kind="brain_decision", payload=payload)))

                    def configure(text_origin, *_):
                        desktop._text_origin = text_origin

                    def consume_events():
                        while not desktop._events.empty():
                            desktop._consume(*desktop._events.get_nowait())

                    def requests():
                        self.assertTrue(desktop._submit(question))
                        yield desktop._requests.get_nowait()
                        consume_events()
                        effect.assert_not_called()
                        if mode == "invented":
                            self.assertTrue(desktop._requests.empty())
                            return
                        self.assertFalse(desktop._confirm_target())
                        yield desktop._requests.get_nowait()
                        consume_events()
                        effect.assert_not_called()
                        if form:
                            self.assertIn("Şehir", desktop.view.offer_target.call_args.args[0])
                            self.assertIn("Ankara", desktop.view.offer_target.call_args.args[0])
                            self.assertIn("701", desktop.view.offer_target.call_args.args[0])
                        if mode == "cancelled":
                            desktop._cancel_target()
                            self.assertFalse(desktop._confirm_target())
                            return
                        self.assertTrue(desktop._confirm_target())
                        self.assertFalse(desktop._confirm_target())
                        approved = desktop._requests.get_nowait()
                        yield approved
                        yield approved

                    desktop.configure = configure
                    desktop.requests = requests
                    desktop.after_render = lambda callback: callback()
                    hub = ProviderHub((ProviderBinding(route, ControlledModel(), (ModelClass.BRAIN,)),))
                    with patch("jarvis.__main__.WindowsDevice") as device, redirect_stdout(io.StringIO()) as out:
                        native = device.return_value
                        native.wait_for_desktop_handoff.side_effect = (
                            SimpleNamespace(identity=target, title="Deneme"), OSError("wrong window")
                            if mode == "wrong_window" else None)
                        native.observe_named_menu.return_value = "menu-token"
                        native.observe_named_form.return_value = ("field-one", "field-two")
                        effect = native.write_foreground_form if form else native.expand_foreground_menu
                        effect.side_effect = lambda *args, admit: "known-target" if admit("known-target") else False
                        self.assertEqual(text_session(profile, perf_counter(), hub=hub, desktop=desktop,
                                                      route=route), 0)
                        self.assertEqual(effect.call_count, int(mode == "confirmed"))
                    self.assertEqual(len(seen), 1)
                    self.assertIn(preview, seen[0])
                    self.assertNotIn(operation, seen[0])
                    self.assertNotIn("Do not treat me as a receipt.", out.getvalue())

    def test_explicit_notepad_return_uses_current_desktop_session_once(self):
        from unittest.mock import Mock

        class Desktop:
            def __init__(self):
                self.ui = DesktopSession(Mock())
                self.ui.root.wm_frame.return_value = "0x40"
                self.replies = []

            def configure(self, text_origin, voice_origin, *_):
                self.ui._text_origin = text_origin
                self.assertions = (self.ui._return_to_notepad(), self.ui._return_to_notepad())

            def requests(self):
                item = self.ui._requests.get_nowait()
                return iter((item, item))

            def reply(self, text, spoken, *, result=None):
                self.replies.append(text)
                if result is not None:
                    result.after_render()

            working = request_status = Mock()
            def local_effect_allowed(self):
                return self.ui.local_effect_allowed()

        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            desktop = Desktop()
            profile = ProfilePaths(Path(tmp) / "fixture")
            conversation = Memory(profile).create_conversation(datetime.now(timezone.utc))
            with (patch("jarvis.__main__.WindowsDevice") as device,
                  patch("jarvis.__main__.brain_decide") as brain):
                native = device.return_value
                native.notepad_return_binding.return_value = "bound"
                def activate(value, *, admit):
                    self.assertEqual(value, "bound")
                    self.assertTrue(admit("verified native target"))
                    return "verified native target"
                native.activate_packaged_window.side_effect = activate
                code = text_session(profile, perf_counter(), hub=None, desktop=desktop,
                                    conversation_id=conversation)
            self.assertEqual(code, 0)
            self.assertEqual(desktop.assertions, (True, False))
            native.notepad_return_binding.assert_called_once_with(64)
            native.activate_packaged_window.assert_called_once()
            brain.assert_not_called()
            (turn,) = Memory(profile).history(conversation)
            self.assertEqual(turn.request.session_id, desktop.ui._text_origin.session_id)
            self.assertIs(turn.request.source, RequestSource.UI)
            self.assertIsNotNone(turn.reply)
            self.assertEqual(len(desktop.replies), 1)

    def test_new_text_saved_locally_in_one_desktop_session_without_replay(self):
        from unittest.mock import Mock

        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out:
            path = Path(tmp) / "result.txt"
            text = "Sonu\u00e7: 12"
            profile = ProfilePaths(Path(tmp) / "fixture")
            memory = Memory(profile)
            conversation = memory.create_conversation(datetime.now(timezone.utc))
            desktop = DesktopSession(Mock())
            replies = []

            def configure(text_origin, voice_origin, *_):
                desktop._text_origin = text_origin
                self.assertFalse(desktop._save_new_text("", text))
                self.assertTrue(desktop._save_new_text(str(path), text))
                self.assertFalse(desktop._save_new_text(str(path), text))
                request = desktop._requests.get_nowait()
                desktop._requests.put(request)
                desktop._requests.put(request)
                desktop._requests.put(None)

            desktop.configure = configure
            desktop.reply = lambda response, spoken, **_: replies.append(response)
            with patch("jarvis.__main__.brain_decide") as brain:
                self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=desktop,
                                              conversation_id=conversation), 0)
            self.assertEqual(path.read_text(encoding="utf-8"), text)
            (turn,) = memory.history(conversation)
            self.assertIs(turn.request.source, RequestSource.UI)
            self.assertEqual(turn.request.session_id, desktop._text_origin.session_id)
            self.assertEqual(replies, ["Yeni metin dosyas\u0131 kaydedildi ve do\u011fruland\u0131."])
            brain.assert_not_called()
            self.assertNotIn(text, out.getvalue())
            logs = (profile.log_dir / "events.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("result.txt", logs)
            self.assertEqual(sum(json.loads(line)["event"] == "worker.result" for line in logs.splitlines()), 1)

    def test_desktop_rejects_same_bytes_in_a_replacement_saved_file(self):
        from unittest.mock import Mock

        for opened_first in (False, True):
            with (self.subTest(opened_first=opened_first), tempfile.TemporaryDirectory() as tmp,
                  redirect_stdout(io.StringIO())):
                path = Path(tmp).resolve() / "result.txt"
                original = path.with_name("original.txt")
                source = "Sonuc: 12"
                profile = ProfilePaths(Path(tmp) / "fixture")
                desktop = DesktopSession(Mock())
                desktop.view = Mock()
                desktop.configure = lambda origin, *_: setattr(desktop, "_text_origin", origin)

                def drain():
                    while not desktop._events.empty():
                        desktop._consume(*desktop._events.get_nowait())

                def requests():
                    self.assertTrue(desktop._save_new_text(str(path), source))
                    yield desktop._requests.get_nowait()
                    drain()
                    if opened_first:
                        self.assertTrue(desktop._open_saved_notepad())
                        yield desktop._requests.get_nowait()
                        drain()
                    path.rename(original)
                    path.write_bytes(original.read_bytes())
                    self.assertTrue(desktop._open_saved_notepad())
                    yield desktop._requests.get_nowait()

                desktop.requests = requests
                with (patch("jarvis.windows_device._handoff_notepad", return_value=True) as handoff,
                      patch("jarvis.windows_device.WindowsDevice._verify_notepad_path") as proof):
                    self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=desktop), 0)
                self.assertEqual(handoff.call_count, int(opened_first))
                self.assertEqual(proof.call_count, int(opened_first))
                self.assertEqual(path.read_bytes(), original.read_bytes())

    def test_desktop_opens_only_last_verified_save_and_reports_only_exact_proof(self):
        from unittest.mock import Mock
        from jarvis.windows_device import WindowsDevice

        for proved in (True, False):
            with (self.subTest(proved=proved), tempfile.TemporaryDirectory() as tmp,
                  redirect_stdout(io.StringIO()) as out):
                path = Path(tmp) / "result.txt"
                source = "Sonuc: 12"
                profile = ProfilePaths(Path(tmp) / "fixture")
                desktop = DesktopSession(Mock())
                replies = []

                def requests():
                    self.assertFalse(desktop._open_saved_notepad())
                    self.assertTrue(desktop._save_new_text(str(path), source))
                    yield desktop._requests.get_nowait()
                    while not desktop._events.empty():
                        desktop._consume(*desktop._events.get_nowait())
                    self.assertTrue(desktop._open_saved_notepad())
                    yield desktop._requests.get_nowait()
                    if not proved:
                        while not desktop._events.empty():
                            desktop._consume(*desktop._events.get_nowait())
                        self.assertTrue(desktop._open_saved_notepad())
                        yield desktop._requests.get_nowait()

                def configure(origin, *_):
                    desktop._text_origin = origin

                def open_native(value, text, *, admit, cancelled, saved_identity):
                    self.assertEqual((value, text), (str(path), source))
                    self.assertEqual(saved_identity, WindowsDevice._saved_file_identity(path.stat()))
                    self.assertTrue(admit(str(path)))
                    self.assertFalse(cancelled.is_set())
                    if not proved:
                        raise OSError("exact path absent")
                    return str(path)

                desktop.configure = configure
                desktop.requests = requests
                reply = desktop.reply

                def capture(response, spoken, **kwargs):
                    replies.append(response)
                    reply(response, spoken, **kwargs)

                desktop.reply = capture
                with (patch.object(WindowsDevice, "open_saved_notepad", create=True,
                                   side_effect=open_native) as native,
                      patch.object(WindowsDevice, "verify_open_saved_notepad", create=True,
                                   return_value=True) as recheck,
                      patch("jarvis.__main__.brain_decide") as brain):
                    self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=desktop), 0)
                native.assert_called_once()
                if proved:
                    recheck.assert_not_called()
                else:
                    recheck.assert_called_once_with(str(path), source, cancelled=desktop._closed,
                                                    saved_identity=WindowsDevice._saved_file_identity(path.stat()))
                    events = []
                    while not desktop._events.empty():
                        events.append(desktop._events.get_nowait())
                    self.assertTrue(any(code == "request_status" and "tekrar" in value
                                        for code, value in events))
                brain.assert_not_called()
                self.assertEqual(path.read_text(encoding="utf-8"), source)
                self.assertEqual("Not Defteri" in replies[-1] and "do\u011fruland\u0131" in replies[-1], proved)
                self.assertNotIn(source, out.getvalue())
                self.assertNotIn(str(path), out.getvalue())

    def test_desktop_close_during_save_admission_leaves_no_file(self):
        from unittest.mock import Mock

        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            target = Path(tmp) / "cancelled.txt"
            desktop = DesktopSession(Mock())
            profile = ProfilePaths(Path(tmp) / "fixture")
            conversation = Memory(profile).create_conversation(datetime.now(timezone.utc))
            responses = []
            admissions = []
            admit = GoalCore.admit_direct

            def configure(text_origin, voice_origin, *_):
                desktop._text_origin = text_origin
                self.assertTrue(desktop._save_new_text(str(target), "do not write"))
                desktop._requests.put(None)

            def close_while_admitted(core, auth, conversation_id, identity):
                verdict = admit(core, auth, conversation_id, identity)
                admissions.append(verdict)
                desktop.close()
                return verdict

            desktop.configure = configure
            desktop.reply = lambda response, spoken, **_: responses.append(response)
            with patch.object(GoalCore, "admit_direct", close_while_admitted):
                self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=desktop,
                                              conversation_id=conversation), 0)
            self.assertEqual(admissions, [True])
            self.assertFalse(target.exists())
            self.assertEqual(len(responses), 1)
            self.assertNotIn("kaydedildi", responses[0])

    def test_written_calculator_request_uses_brain_and_local_result(self):
        from unittest.mock import Mock
        from jarvis.windows_device import WindowsDevice

        display = "Synthetic display: 481529"
        for requested_scope, verified in (("calculator", True), ("notepad", False)):
            with self.subTest(scope=requested_scope), tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out:
                profile = ProfilePaths(Path(tmp) / "fixture")
                memory = Memory(profile)
                conversation = memory.create_conversation(datetime.now(timezone.utc))
                desktop = DesktopSession(Mock())
                desktop.calculator_result = Mock()
                captured = []
                route = ModelRoute("fixture", "local-test", ModelAccess.LOCAL)

                class ControlledModel:
                    async def generate(self, route, call, *, credential):
                        captured.append("\n".join(part.text for part in call.messages))
                        payload = dict(kind="task", intent="read the calculator result", relation="new",
                                       task_shape="direct", domain_id="pc", expert_id="pc", memory_question=False,
                                       references=[], missing_fields=[],
                                       action=dict(capability_id="pc.read_calculator_result",
                                                   arguments=[dict(name="scope", value=requested_scope)]),
                                       reply="Synthetic model guess: 999999")
                        return ModelReply(route.model_id, json.dumps(dict(schema_version=1, kind="brain_decision",
                                                                           payload=payload)))

                def configure(text_origin, *_):
                    desktop._text_origin = text_origin
                    self.assertTrue(desktop._submit("Hesap Makinesinin ekraninda hangi sonuc var?"))
                    desktop._requests.put(None)

                desktop.configure = configure
                hub = ProviderHub((ProviderBinding(route, ControlledModel(), (ModelClass.BRAIN,)),))
                with patch.object(WindowsDevice, "read_calculator_result", return_value=display) as read:
                    self.assertEqual(text_session(profile, perf_counter(), hub=hub, desktop=desktop, route=route,
                                                  conversation_id=conversation), 0)
                self.assertEqual(len(captured), 1)
                self.assertIn("pc.read_calculator_result", captured[0])
                self.assertNotIn("pc.save_new_text", captured[0])
                desktop.calculator_result.assert_called_once_with(display if verified else None)
                self.assertEqual(read.call_count, int(verified))
                self.assertNotIn(display, repr(memory.history(conversation)))
                self.assertNotIn(display, out.getvalue())
                self.assertNotIn("999999", out.getvalue())
                self.assertNotIn(display, (profile.log_dir / "events.jsonl").read_text(encoding="utf-8"))

    def test_normal_calculator_transfer_uses_local_selection_and_never_persists_display(self):
        from unittest.mock import Mock
        from jarvis.windows_device import WindowsDevice

        display = "Fixture display 481793"
        for mode in ("choose", "cancel", "no_read", "existing", "wrong_seed", "uncertain"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out:
                profile = ProfilePaths(Path(tmp) / "fixture")
                conversation = Memory(profile).create_conversation(datetime.now(timezone.utc))
                target = Path(tmp).resolve() / "selected.txt"
                if mode == "existing":
                    target.write_text("Existing file, keep it", encoding="utf-8")
                desktop = DesktopSession(Mock())
                desktop.choose_document_path = Mock(return_value=None if mode == "cancel" else str(target))
                desktop.saved_text = Mock(wraps=desktop.saved_text)
                captured = []
                route = ModelRoute("fixture", "local-test", ModelAccess.LOCAL)

                class ControlledModel:
                    async def generate(self, route, call, *, credential):
                        captured.append("\n".join(part.text for part in call.messages))
                        decision = dict(kind="task", intent="transfer the calculator result", relation="new",
                                        task_shape="long", domain_id="pc", expert_id="pc",
                                        references=[], missing_fields=[], memory_question=False, reply="Local transfer",
                                        action=None, plan_seed=dict(capability_id="pc.read_calculator_result",
                                            arguments=[dict(name="scope", value="calculator" if mode == "wrong_seed" else "calculator_document")]))
                        return ModelReply(route.model_id, json.dumps(dict(schema_version=1, kind="brain_decision",
                                                                           payload=decision)))

                def configure(text_origin, *_):
                    desktop._text_origin = text_origin
                    self.assertTrue(desktop._submit("Hesap sonucunu yeni dosyaya koy ve Not Defteri'nde ac."))
                    desktop._requests.put(None)

                desktop.configure = configure
                hub = ProviderHub((ProviderBinding(route, ControlledModel(), (ModelClass.BRAIN,)),))
                with (patch.object(WindowsDevice, "read_calculator_result",
                                   return_value=None if mode == "no_read" else display) as read,
                      patch("jarvis.windows_device._handoff_notepad", return_value=True) as handoff,
                      patch.object(WindowsDevice, "_wait_for_notepad_path",
                                   side_effect=OSError("not foreground") if mode == "uncertain" else None)):
                    self.assertEqual(text_session(profile, perf_counter(), hub=hub, desktop=desktop, route=route,
                                                  conversation_id=conversation), 0)
                self.assertEqual(read.call_count, int(mode != "wrong_seed"), out.getvalue())
                self.assertEqual(desktop.choose_document_path.call_count, int(mode not in ("no_read", "wrong_seed")))
                self.assertEqual(handoff.call_count, int(mode in ("choose", "uncertain")))
                self.assertEqual(target.exists(), mode in ("choose", "existing", "uncertain"))
                if mode == "existing":
                    self.assertEqual(target.read_text(encoding="utf-8"), "Existing file, keep it")
                if mode in ("choose", "uncertain"):
                    self.assertEqual(target.read_text(encoding="utf-8"), display)
                    handoff.assert_called_once_with(target)
                if mode == "uncertain":
                    desktop.saved_text.assert_called_once_with(
                        str(target), display, WindowsDevice._saved_file_identity(target.stat()), verify_only=True, ticket=ANY)
                else:
                    desktop.saved_text.assert_not_called()
                self.assertEqual(len(captured), 1)
                self.assertNotIn(display, captured[0] + out.getvalue())
                for local in profile.root.rglob("*"):
                    if local.is_file():
                        self.assertNotIn(display.encode(), local.read_bytes(), local.name)

    def test_calculator_result_cannot_enter_standalone_control_history(self):
        with (patch("jarvis.__main__.sys.argv", ["jarvis", "--control", "pc.read_calculator_result", "calculator"]),
              patch("jarvis.__main__.development_profile") as profile, patch("sys.stderr", io.StringIO()),
              self.assertRaises(SystemExit) as error):
            main()
        self.assertEqual(error.exception.code, 2)
        profile.assert_not_called()

    def test_calculator_result_saved_after_explicit_choice_without_model_or_history_leak(self):
        from unittest.mock import Mock
        from jarvis.windows_device import WindowsDevice

        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out:
            target = Path(tmp) / "calculation.txt"
            expected = "Synthetic display: 481529"
            profile = ProfilePaths(Path(tmp) / "fixture")
            memory = Memory(profile)
            conversation = memory.create_conversation(datetime.now(timezone.utc))
            desktop = DesktopSession(Mock())
            desktop.view = Mock()
            original_result_handler = desktop.calculator_result

            def configure(text_origin, voice_origin, *_):
                desktop._text_origin = text_origin
                self.assertTrue(desktop._read_calculator_result())

            def choose_save(value):
                self.assertEqual(value, expected)
                original_result_handler(value)
                desktop._consume(*desktop._events.get_nowait())  # Begin working.
                desktop._consume(*desktop._events.get_nowait())  # End working.
                desktop._consume(*desktop._events.get_nowait())  # Show local result.
                desktop.view.offer_calculator_result.assert_called_once_with(expected)
                self.assertFalse(target.exists(), "observation must never write a file")
                self.assertTrue(desktop._save_new_text(str(target), value))
                desktop._requests.put(None)

            desktop.configure = configure
            desktop.calculator_result = choose_save
            with (patch.object(WindowsDevice, "read_calculator_result", return_value=expected),
                  patch("jarvis.__main__.brain_decide") as brain):
                self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=desktop,
                                              conversation_id=conversation), 0)
            brain.assert_not_called()
            self.assertEqual(target.read_text(encoding="utf-8"), expected)
            turns = memory.history(conversation)
            self.assertEqual([turn.request.source for turn in turns], [RequestSource.UI] * 2)
            self.assertEqual({turn.request.session_id for turn in turns}, {desktop._text_origin.session_id})
            self.assertNotIn(expected, repr(turns))
            self.assertNotIn(expected, out.getvalue())
            self.assertNotIn(expected, (profile.log_dir / "events.jsonl").read_text(encoding="utf-8"))

    def test_delivery_ack_follows_visible_message_even_with_full_history(self):
        from unittest.mock import Mock
        ui = DesktopSession(Mock())
        ui.view = Mock()
        ui._text_origin = RequestOrigin(uuid4().hex, "local", "p", RequestSource.TEXT)
        seen, delivered = set(), []
        def render(snapshot):
            seen.update(m.text for m in snapshot.messages)
            return True

        ui.view.render.side_effect = render

        def acknowledge(text):
            self.assertIn(text, seen)
            delivered.append(text)

        messages = [str(i) for i in range(41)]
        for text in messages:
            ui.result(DesktopResult(("p", "conversation", text, 1), text, lambda text=text: acknowledge(text)))
        thread = Mock()
        for _ in messages:
            ui._refresh(thread)
        self.assertEqual(delivered, messages)
        ui.view.render.side_effect = lambda snapshot: False
        ui.result(DesktopResult(("p", "conversation", "rejected", 1), "rejected",
                                lambda: self.fail("no acknowledgement on rejected render")))
        ui._refresh(thread)
        ui.close()
        ui.result(DesktopResult(("p", "conversation", "closed", 1), "closed",
                                lambda: self.fail("no acknowledgement after close")))
        ui._refresh(thread)

    def test_keyed_result_retry_updates_one_row_and_same_text_other_results_survive(self):
        from unittest.mock import Mock
        ui = DesktopSession(Mock())
        ui.view = Mock()
        ui.view.render.return_value = True
        ui._text_origin = RequestOrigin(uuid4().hex, "local", "p", RequestSource.TEXT)
        a = ("p", "conversation", "goal-a", 1)
        b = ("p", "conversation", "goal-b", 1)
        a2 = ("p", "conversation", "goal-a", 2)
        failed = Mock(side_effect=OSError("ack interrupted"))
        acknowledged = Mock()
        ui.result(DesktopResult(a, "same", failed))
        ui._refresh(Mock())
        failed.assert_called_once()
        ui.result(DesktopResult(b, "same", acknowledged))
        ui.result(DesktopResult(a, "same", acknowledged))
        ui.result(DesktopResult(a2, "same", acknowledged))
        for _ in range(3):
            ui._refresh(Mock())
        visible = ui.view.render.call_args.args[0].messages
        self.assertEqual([m.text for m in visible], ["same"] * 3)
        self.assertEqual(acknowledged.call_count, 3)

    def test_desktop_confirmation_previews_exact_volume_and_rejects_close(self):
        ui = DesktopSession(None)
        confirmed = []
        ask = ui.confirm_plan_volume
        t = Thread(target=lambda: confirmed.append(ask(26)))
        t.start()
        try:
            code, details = ui._events.get(timeout=1)
            self.assertEqual(confirmed, [], "preview itself must not approve the action")
            with patch("tkinter.messagebox.askyesno", return_value=True) as prompt:
                ui._consume(code, details)
            self.assertIn("%26", prompt.call_args.args[1])
        finally:
            ui.close()
            t.join(timeout=2)
        self.assertEqual(confirmed, [True])
        self.assertFalse(ask(26))

    def test_document_picker_returns_only_current_local_choice(self):
        for mode in ("chosen", "cancelled", "closed"):
            with self.subTest(mode=mode):
                ui = DesktopSession(None)
                destination = r"C:\fixture\result.txt"
                choices = []
                choose = ui.choose_document_path
                t = Thread(target=lambda: choices.append(choose()))
                t.start()
                try:
                    if not t.is_alive():
                        self.fail("document selection did not wait for the desktop")
                    code, details = ui._events.get(timeout=1)
                    self.assertEqual(choices, [])
                    self.assertFalse(ui.confirm_plan_volume(26))

                    def show(**_):
                        if mode == "closed":
                            ui.close()
                        return "" if mode == "cancelled" else destination

                    with patch("tkinter.filedialog.asksaveasfilename", side_effect=show) as prompt:
                        ui._consume(code, details)
                    prompt.assert_called_once()
                    self.assertEqual(prompt.call_args.kwargs["defaultextension"], ".txt")
                    self.assertFalse(prompt.call_args.kwargs["confirmoverwrite"])
                finally:
                    ui.close()
                    t.join(timeout=2)
                self.assertFalse(t.is_alive())
                self.assertEqual(choices, [destination if mode == "chosen" else None])
                self.assertIsNone(choose())

    def test_uncertain_document_button_only_submits_a_read_only_recheck(self):
        from unittest.mock import Mock
        from jarvis.desktop_session import DesktopSavedNotepad

        ui = DesktopSession(None)
        ui.view = Mock()
        ui._text_origin = RequestOrigin(uuid4().hex, "local", "fixture", RequestSource.TEXT)
        old = ui.track_document_transfer()
        ui.saved_text("already-shown.txt", "previous", "a" * 64, verify_only=True, ticket=old)
        while not ui._events.empty():
            ui._consume(*ui._events.get_nowait())
        ui.view.offer_saved_text.assert_called_with(True, verify_only=True)

        current = ui.track_document_transfer()
        self.assertFalse(ui._open_saved_notepad())
        self.assertTrue(ui._requests.empty())
        while not ui._events.empty():
            ui._consume(*ui._events.get_nowait())
        ui.view.offer_saved_text.assert_called_with(False, verify_only=False)
        ui.view.offer_saved_text.reset_mock()
        ui.saved_text("old.txt", "old", "a" * 64, verify_only=True, ticket=old)
        ui._consume(*ui._events.get_nowait())
        self.assertFalse(ui._open_saved_notepad())
        ui.saved_text("chosen.txt", "local", "b" * 64, verify_only=True, ticket=current)
        ui._consume(*ui._events.get_nowait())
        ui.view.offer_saved_text.assert_called_once_with(True, verify_only=True)
        self.assertTrue(ui._open_saved_notepad())
        item = ui._requests.get_nowait()
        self.assertIsInstance(item, DesktopSavedNotepad)
        self.assertIs(item.verify_stop, ui._closed)
        self.assertEqual((item.path, item.text, item.saved_identity), ("chosen.txt", "local", "b" * 64))
        ui.close()

    def test_capture_priority_ends_on_final_not_on_button_release(self):
        self._capture_priority_waits_for_stream_return(close=False)

    def test_window_close_does_not_release_active_capture(self):
        self._capture_priority_waits_for_stream_return(close=True)

    def _capture_priority_waits_for_stream_return(self, *, close):
        ui = DesktopSession(None)
        transitions = []
        stopping, finish = Event(), Event()

        class Audio:
            PortAudioError = OSError

        def held_capture(_recognizer, _audio, _device, stop, **_):
            if stop.wait(3):
                stopping.set()
            finish.wait(3)
            return None, None

        with patch("jarvis.desktop_session.open_microphone",
                   return_value=(object(), Audio(), None)), patch(
                       "jarvis.desktop_session.capture", side_effect=held_capture):
            ui.configure(None, None, None, Path("controlled"), None, (), transitions.append)
            _, (_, _, _, mic) = ui._events.get_nowait()
            ui._microphone = mic  # Tk rendering is out of scope; use the real capture controls.
            ui._control(Control.BEGIN_CAPTURE)
            try:
                self.assertEqual(transitions, [True])
                if close:
                    ui.close()
                else:
                    ui._control(Control.END_CAPTURE)
                self.assertTrue(stopping.wait(3))
                self.assertEqual(transitions, [True])
            finally:
                finish.set()
                ui._capture_thread.join(timeout=3)
            self.assertFalse(ui._capture_thread.is_alive())
            ui._consume(*ui._events.get_nowait())
            self.assertEqual(transitions, [True, False])

    def test_window_closes_while_pending_work_is_still_draining(self):
        started, draining, release, completed = (Event() for _ in range(4))

        class Root:
            visible = True
            def title(self, _title):
                pass

            def minsize(self, *_size):
                pass

            def protocol(self, _name, close):
                self.close_window = close

            def after(self, *_args):
                pass

            def destroy(self):
                self.visible = False

            def mainloop(self):
                try:
                    self.assert_window_close()
                except BaseException as error:
                    self.error = error
                finally:
                    release.set()

        root = Root()

        def assert_window_close():
            self.assertTrue(started.wait(3))
            root.close_window()
            self.assertTrue(draining.wait(3))
            self.assertFalse(completed.is_set())
            self.assertFalse(root.visible, "window stays visible until background work finishes")

        def session(ui):
            started.set()
            for _ in ui.requests():
                raise AssertionError("no user request expected")
            draining.set()
            if not release.wait(3):
                return 1
            completed.set()
            return 0

        root.assert_window_close = assert_window_close
        root.error = None
        self.assertEqual(DesktopSession(root).run(session), 0)
        if root.error is not None:
            raise root.error
        self.assertTrue(completed.is_set())


class TextSessionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.profile = ProfilePaths(Path(directory.name) / "session")
        self.memory = Memory(self.profile)
        self.conversation = self.memory.create_conversation(datetime.now(timezone.utc))
        self.primary = ModelRoute("first", "one", ModelAccess.FREE_REMOTE)
        second = ModelRoute("second", "two", ModelAccess.FREE_REMOTE)
        for route in (self.primary, second):
            ProfileSecrets(self.profile).write(route.provider_id, "synthetic")
        self.hub = ProviderHub(tuple(ProviderBinding(route, self, (ModelClass.BRAIN,))
                                     for route in (self.primary, second)),
                               alternatives=((self.primary, second),))
        self.answers = []

    async def generate(self, route, call, *, credential):
        if route == self.primary:
            raise ProviderError(ProviderProblem.RATE_LIMITED, retry_after=60)
        payload = dict(kind="chat", intent="sohbet", relation="new", task_shape=None, memory_question=False,
                       domain_id=None, expert_id=None, references=[], missing_fields=[],
                       action=None, reply="Merhaba")
        payload.update(self.answers.pop(0))
        return ModelReply(route.model_id, json.dumps(dict(schema_version=1,
                                                         kind="brain_decision", payload=payload)))

    def session(self, text, *answers, allow_remote_recall=False):
        self.answers = list(answers)
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO(text)), redirect_stdout(output):
            self.assertEqual(text_session(self.profile, perf_counter(), hub=self.hub,
                                          route=self.primary, allow_alternative=True,
                                          allow_remote_recall=allow_remote_recall,
                                          conversation_id=self.conversation), 0)
        self.assertEqual(self.answers, [])
        return output.getvalue()

    def test_default_cloud_reads_local_record_without_sending_value(self):
        fact = self.memory.set_knowledge("favori renk kodum", "VALUE_MARKER_941",
                                         source="fixture", updated_at=datetime.now(timezone.utc))
        request = "Kayıtlı favori renk kodum neydi?"
        choices = {"memory_question": True, "reply": "Tahmin: DUMMY",
                   "memory_target": {"label": "favori renk kodu", "mention": "favori renk kodum"}}
        prompts = []
        original = self.generate
        async def capture(route, call, **kwargs):
            prompts.extend(message.text for message in call.messages)
            return await original(route, call, **kwargs)
        with patch.object(self, "generate", capture):
            # ProviderBinding was created with this adapter instance.
            out = self.session(request + "\n", choices)
            self.assertIn(fact.value, out)
            self.assertNotIn("DUMMY", out)
            self.assertTrue(self.memory.delete_knowledge(fact.key, expected_version=fact.version))
            after = self.session(request + "\n", choices)
            self.assertIn("kayıt bulamadım", after)
            self.assertNotIn(fact.value, after)
        self.assertTrue(prompts)
        self.assertNotIn(fact.value, " ".join(prompts))

    def test_memory_target_handles_turkish_inflection_and_refuses_negated_record(self):
        fact = self.memory.set_knowledge("renk kodu", "VALUE_COLOR_731",
                                         source="fixture-color", updated_at=datetime.now(timezone.utc))
        self.memory.set_knowledge("şehir", "VALUE_CITY_682",
                                  source="fixture-city", updated_at=datetime.now(timezone.utc))
        choices = {"memory_question": True, "reply": "Tahmin: DUMMY"}
        out = self.session("Renk kodumu hatırlıyor musun?\n",
                           dict(choices, memory_target={"label": "renk kodu", "mention": "Renk kodumu"}))
        self.assertIn(fact.value, out)
        self.assertNotIn("VALUE_CITY_682", out)
        self.assertTrue(self.memory.delete_knowledge(fact.key, expected_version=fact.version))
        out = self.session("Şehir değil, renk kodu neydi?\n",
                           dict(choices, memory_target={"label": "renk kodu", "mention": "renk kodu"}))
        self.assertIn("kayıt bulamadım", out)
        self.assertNotIn("VALUE_CITY_682", out)
        forged = self.session("Renk kodu neydi?\n",
                              dict(choices, memory_target={"label": "şehir", "mention": "şehir"}))
        self.assertIn("kayıt bulamadım", forged)
        self.assertNotIn("VALUE_CITY_682", forged)

    def test_memory_target_matches_confirmed_turkish_suffix_but_not_neighbouring_records(self):
        now = datetime.now(timezone.utc)
        flower = self.memory.set_knowledge("favori çiçek", "FLOWER_FIXTURE_126",
                                           source="fixture-flower", updated_at=now)
        self.memory.set_knowledge("bahçe çiçek", "OTHER_FIXTURE_129",
                                  source="fixture-other", updated_at=now)
        choice = {"memory_question": True, "reply": "Tahmin",
                  "memory_target": {"label": "favori çiçeği", "mention": "favori çiçeğimi"}}
        out = self.session("Sana favori çiçeğimi söylemiştim, hangisiydi?\n", choice)
        self.assertIn(flower.value, out)
        self.assertNotIn("OTHER_FIXTURE_129", out)
        clipped = dict(choice, memory_target={"label": "favori çiçek", "mention": "favori çiçeği"})
        self.assertIn(flower.value, self.session("Favori çiçeğimi hatırlat.\n", clipped))
        unrelated = self.session("Bahçe çiçeğimi göster.\n", clipped)
        self.assertIn("kayıt bulamadım", unrelated)
        self.assertNotIn(flower.value, unrelated)
        noun_only = dict(choice, memory_target={"label": "çiçek", "mention": "favori çiçeğimi"})
        self.assertIn(flower.value, self.session("Favori çiçeğimi hatırlat.\n", noun_only))
        bare = self.memory.set_knowledge("çiçek", "BARE_FIXTURE_143",
                                         source="fixture-bare", updated_at=now)
        ambiguous = self.session("Favori çiçeğimi hatırlat.\n", noun_only)
        self.assertIn("kayıt bulamadım", ambiguous)
        self.assertTrue(self.memory.delete_knowledge(bare.key, expected_version=bare.version))
        collision = self.memory.set_knowledge("favori çiçeği", "COLLISION_137",
                                              source="fixture-collision", updated_at=now)
        ambiguous = self.session("Favori çiçeğimi hatırlatır mısın?\n", choice)
        self.assertIn("kayıt bulamadım", ambiguous)
        self.assertNotIn(collision.value, ambiguous)
        self.assertIn("kayıt bulamadım", self.session("Favori çiçeğimi hatırlat.\n", clipped))
        self.assertTrue(self.memory.delete_knowledge(collision.key, expected_version=collision.version))
        self.assertTrue(self.memory.delete_knowledge(flower.key, expected_version=flower.version))
        missing = self.session("Bahçe çiçeği değil, favori çiçeğimi geri söyle.\n", choice)
        self.assertIn("kayıt bulamadım", missing)
        self.assertNotIn("OTHER_FIXTURE_129", missing)
        self.memory.set_knowledge("çiçek", "BARE_FIXTURE_144", source="fixture-bare", updated_at=now)
        missing = self.session("Favori çiçeğimi hatırlat.\n", noun_only)
        self.assertIn("kayıt bulamadım", missing)
        self.assertNotIn("BARE_FIXTURE_144", missing)

    def test_memory_matches_possessive_record_name_without_falling_back(self):
        now = datetime.now(timezone.utc)
        saved = self.memory.set_knowledge("salon perdesi rengi", "SALON_FIXTURE_921",
                                          source="fixture-salon", updated_at=now)
        other = self.memory.set_knowledge("mutfak perdesi rengi", "MUTFAK_FIXTURE_726",
                                          source="fixture-kitchen", updated_at=now)

        def ask(text, label, mention):
            return self.session(text + "\n", {
                "memory_question": True, "reply": "Tahmin",
                "memory_target": {"label": label, "mention": mention},
            })

        question = "Salon perdesinin rengini hatırlatır mısın?"
        mention = "Salon perdesinin rengini"
        with self.subTest("observed full name"):
            for label in (saved.key, "salon perdesinin rengi", mention):
                out = ask(question, label, mention)
                self.assertIn(saved.value, out)
                self.assertNotIn(other.value, out)
        with self.subTest("the complete inflection is observed despite a clipped quote"):
            out = ask(question, saved.key, "salon perdesinin rengi")
            self.assertIn(saved.value, out)
            out = ask("Mutfak perdesinin rengini söyle.", saved.key, "salon perdesinin rengi")
            self.assertIn("kayıt bulamadım", out)
            self.assertNotIn(saved.value, out)
        with self.subTest("a different qualifier cannot substitute for the target"):
            out = ask(question, other.key, mention)
            self.assertIn("kayıt bulamadım", out)
            self.assertNotIn(other.value, out)
        literal = self.memory.set_knowledge("salon perdesinin rengi", "COLLISION_FIXTURE_761",
                                            source="fixture-collision", updated_at=now)
        for query, quote in (
            ("Salon perdesi rengi neydi?", "salon perdesi rengi"),
            ("Salon perdesinin rengi neydi?", "salon perdesinin rengi"),
            (question, mention),
            (question, "salon perdesinin rengi"),
        ):
            with self.subTest("both spellings are ambiguous", query=query, quote=quote):
                out = ask(query, quote, quote)
                self.assertIn("kayıt bulamadım", out)
                self.assertNotIn(saved.value, out)
                self.assertNotIn(literal.value, out)
        self.assertTrue(self.memory.delete_knowledge(saved.key, expected_version=saved.version))
        out = ask("Salon perdesi rengi neydi?", saved.key, saved.key)
        self.assertIn(literal.value, out)
        self.assertNotIn(other.value, out)
        self.assertTrue(self.memory.delete_knowledge(literal.key, expected_version=literal.version))
        out = ask(question, saved.key, mention)
        self.assertIn("kayıt bulamadım", out)
        self.assertNotIn(other.value, out)

    def test_memory_resolves_possessives_and_rejects_two_spellings_in_both_directions(self):
        now = datetime.now(timezone.utc)

        def save(key, marker):
            return self.memory.set_knowledge(key, marker, source="fixture-audit", updated_at=now)

        def ask(mention):
            return self.session(f"{mention} neydi?\n", {
                "memory_question": True, "reply": "Tahmin",
                "memory_target": {"label": mention, "mention": mention},
            })

        phone = save("telefon numarası", "AUDIT_PHONE_127")
        colour = save("favori renk", "AUDIT_COLOR_618")
        unrelated = save("iş telefonu numarası", "AUDIT_OTHER_706")
        for mention, selected in (("telefon numaramı", phone), ("favori rengimi", colour)):
            with self.subTest(mention=mention):
                out = ask(mention)
                self.assertIn(selected.value, out)
                self.assertNotIn(unrelated.value, out)

        flower = save("favori çiçek", "AUDIT_FLOWER_418")
        alias = save("favori çiçeği", "AUDIT_ALIAS_906")
        for mention in ("favori çiçek", "favori çiçeği", "favori çiçeğimi"):
            with self.subTest(mention=mention):
                out = ask(mention)
                self.assertIn("kayıt bulamadım", out)
                self.assertNotIn(flower.value, out)
                self.assertNotIn(alias.value, out)
        self.assertTrue(self.memory.delete_knowledge(phone.key, expected_version=phone.version))
        out = ask("telefon numaramı")
        self.assertIn("kayıt bulamadım", out)
        self.assertNotIn(unrelated.value, out)

    def test_memory_rejects_ambiguous_single_word_inflections(self):
        now = datetime.now(timezone.utc)
        for index, forms in enumerate((("çiçek", "çiçeği", "çiçeğimi"),
                                       ("renk", "rengi", "rengimi"),
                                       ("ağaç", "ağacı", "ağacımı"))):
            for left, right in ((0, 1), (0, 2), (1, 2)):
                records = [self.memory.set_knowledge(forms[i], f"VALUE_MARKER_{index}_{i}",
                                                     source="fixture", updated_at=now)
                           for i in (left, right)]
                for mention in forms:
                    with self.subTest(left=forms[left], right=forms[right], mention=mention):
                        out = self.session(f"{mention} neydi?\n", {
                            "memory_question": True, "reply": "Tahmin",
                            "memory_target": {"label": mention, "mention": mention},
                        })
                        self.assertIn("kayıt bulamadım", out)
                        self.assertNotIn("VALUE_MARKER_", out)
                for record in records:
                    self.assertTrue(self.memory.delete_knowledge(record.key, expected_version=record.version))

    def test_preference_recall_is_local_unambiguous_and_forgettable(self):
        now = datetime.now(timezone.utc)
        key, value = "hitap tercihi", "PREFERENCE_FIXTURE_341"
        self.memory.set_preference(key, value, updated_at=now)
        answer = {"memory_question": True, "reply": "Tahmin",
                  "memory_target": {"label": key, "mention": key}}
        prompts = []
        generate = self.generate

        async def capture(route, call, **kwargs):
            prompts.extend(m.text for m in call.messages)
            return await generate(route, call, **kwargs)

        def ask():
            out = self.session("Kayıtlı hitap tercihi neydi?\n", answer)
            self.assertTrue(prompts)
            self.assertNotIn(value, "\n".join(prompts))
            prompts.clear()
            return out

        with patch.object(self, "generate", capture):
            first = self.session("Kayıtlı hitap tercihi neydi?\nTeşekkür ederim.\n",
                                 answer, {"reply": "Rica ederim."})
            self.assertIn(value, first)
            self.assertNotIn(value, "\n".join(prompts))
            prompts.clear()
            conflicting = self.memory.set_knowledge(key, "CONFLICTING_FIXTURE_333",
                                                      source="fixture", updated_at=now)
            out = ask()
            self.assertIn("kayıt bulamadım", out)
            self.assertNotIn(value, out)
            self.assertNotIn(conflicting.value, out)
            self.assertTrue(self.memory.delete_knowledge(key, expected_version=conflicting.version))
            self.memory.set_preference(key, "PREFERENCE_UPDATED_521",
                                       updated_at=datetime.now(timezone.utc))
            self.assertIn("PREFERENCE_UPDATED_521", ask())
            self.assertTrue(self.memory.delete_preference(key))
            self.assertIn("kayıt bulamadım", ask())
        replies = tuple(turn.reply for turn in self.memory.history(self.conversation) if turn.reply)
        self.assertTrue(any("Rica ederim" in reply for reply in replies))
        self.assertFalse(any("PREFERENCE_" in reply for reply in replies))

    def test_memory_target_requires_agreement_and_finds_collisions_before_model_label(self):
        now = datetime.now(timezone.utc)
        flower = self.memory.set_knowledge("favori çiçek", "FLOWER_CASE_427",
                                           source="fixture-flower", updated_at=now)
        city = self.memory.set_knowledge("şehir", "CITY_CASE_856", source="fixture-city", updated_at=now)
        def ask(message, label, mention):
            return self.session(message + "\n", {
                "memory_question": True, "reply": "Tahmin",
                "memory_target": {"label": label, "mention": mention},
            })
        for message, mention in (("Renk kodu neydi?", "renk kodu"),
                                 ("Favori çiçeğimi hatırlat.", "favori çiçeğimi")):
            with self.subTest(message=message):
                out = ask(message, "şehir", mention)
                self.assertIn("kayıt bulamadım", out)
                self.assertNotIn(city.value, out)

        self.assertIn(flower.value, ask("Favori çiçeğimi hatırlat.", "çiçek", "favori çiçeği"))
        other = self.memory.set_knowledge("favori çiçeği", "AMBIGUOUS_985",
                                          source="fixture-collision", updated_at=now)
        for label in ("favori çiçek", "favori çiçeği", "çiçek"):
            with self.subTest(label=label):
                out = ask("Favori çiçeğimi hatırlat.", label, "favori çiçeğimi")
                self.assertIn("kayıt bulamadım", out)
                self.assertNotIn(flower.value, out)
                self.assertNotIn(other.value, out)

    def test_reopened_history_stays_local_but_current_session_still_reaches_brain(self):
        old_origin = RequestOrigin(uuid4().hex, "local", self.profile.root.name, RequestSource.TEXT)
        past = old_origin.create(uuid4().hex, datetime.now(timezone.utc), text="PAST_MARKER_673")
        self.memory.record_request(self.conversation, past, origin=old_origin)
        self.memory.record_reply(self.conversation, past.request_id, "PAST_REPLY_673",
                                 provider_id=None, model_id=None, created_at=datetime.now(timezone.utc))
        prompts = []
        original = self.generate
        async def capture(route, call, **kwargs):
            if route != self.primary:
                prompts.append("\n".join(message.text for message in call.messages))
            return await original(route, call, **kwargs)
        with patch.object(self, "generate", capture):
            self.session("THIS_SESSION_491\nBu neydi?\n", {}, {})
        self.assertEqual(len(prompts), 2)
        self.assertIn("THIS_SESSION_491", prompts[1])
        for prompt in prompts:
            self.assertNotIn("PAST_MARKER_673", prompt)
            self.assertNotIn("PAST_REPLY_673", prompt)
            self.assertNotIn(past.request_id, prompt)
        self.assertEqual(self.memory.history(self.conversation)[0].reply, "PAST_REPLY_673")

    def test_resume_renders_pending_reply_once_without_replaying_the_effect(self):
        from unittest.mock import Mock
        from jarvis.core_goals import GoalCore
        from jarvis.windows_device import Level

        class ClosedBeforeRender(DesktopSession):
            def configure(self, origin, *_):
                self._text_origin = origin

            def requests(self):
                self._submit("Sesi 45 yap")
                yield self._requests.get_nowait()

            def reply(self, response, spoken, *, result=None):
                raise KeyboardInterrupt()

        self.session("Bir renk söyle\n", {"reply": "Mavi"})
        core = GoalCore(self.profile)
        with patch("jarvis.__main__.WindowsDevice") as device, redirect_stdout(io.StringIO()):
            instance = device.return_value
            instance.read_level.side_effect = [Level("endpoint", 12), Level("endpoint", 45)]
            self.assertEqual(text_session(self.profile, perf_counter(), hub=None,
                             desktop=ClosedBeforeRender(None), conversation_id=self.conversation), 130)
            history = self.memory.history(self.conversation)
            self.assertIn("gözlenen=45", history[-1].reply)
            self.assertEqual(len(core.pending_results(self.conversation)), 1)
            desktop = DesktopSession(Mock())
            desktop.requests = lambda: iter(())
            self.assertEqual(text_session(self.profile, perf_counter(), hub=None,
                             desktop=desktop, conversation_id=self.conversation), 0)
            self.assertEqual(len(core.pending_results(self.conversation)), 1)
            with (patch("jarvis.desktop_session.ConversationView") as view,
                  patch.object(GoalCore, "presented", side_effect=OSError("interrupted after render")) as ack):
                view.return_value.render.return_value = True
                desktop._refresh(Mock())
                snapshot = view.return_value.render.call_args.args[0]
                ack.assert_called_once()
            self.assertEqual(len(core.pending_results(self.conversation)), 1)
            retry = DesktopSession(Mock())
            retry.requests = lambda: iter(())
            self.assertEqual(text_session(self.profile, perf_counter(), hub=None, desktop=retry,
                                          conversation_id=self.conversation), 0)
            with patch("jarvis.desktop_session.ConversationView") as view:
                view.return_value.render.return_value = True
                retry._refresh(Mock())
                self.assertEqual(view.return_value.render.call_args.args[0].messages, snapshot.messages)
            self.assertEqual([m.text for m in snapshot.messages[:3]],
                             ["Bir renk söyle", history[0].reply, "Sesi 45 yap"])
            self.assertEqual(len(snapshot.messages), 4)
            self.assertIn("45", snapshot.messages[-1].text)
            self.assertFalse(core.pending_results(self.conversation))
            self.assertEqual(self.memory.history(self.conversation), history)
            later = DesktopSession(Mock())
            later.requests = lambda: iter(())
            self.assertEqual(text_session(self.profile, perf_counter(), hub=None, desktop=later,
                                          conversation_id=self.conversation), 0)
            with patch("jarvis.desktop_session.ConversationView") as view:
                view.return_value.render.return_value = True
                later._refresh(Mock())
                self.assertEqual(view.return_value.render.call_args.args[0].messages, snapshot.messages)
            instance.write_level.assert_called_once_with("pc.set_volume", "endpoint", 45)


    def test_forget_keeps_unrelated_chat_and_verified_windows_result(self):
        from jarvis.brain import BrainTurn
        from jarvis.decision import ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation, TaskShape

        now = datetime.now(timezone.utc)
        fact = self.memory.set_knowledge("renk", "turkuaz", source="sentetik kart", updated_at=now)
        origin = RequestOrigin(uuid4().hex, "local", self.profile.root.name, RequestSource.TEXT)
        prior = origin.create(uuid4().hex, now, text="Kayıtlı renk neydi?")
        self.memory.record_request(self.conversation, prior, origin=origin)
        source = ("knowledge", str(fact.version))
        self.memory.record_reply(self.conversation, prior.request_id, "turkuaz",
            provider_id="test", model_id="test", created_at=now, memory_sources=(source,))

        # Ordinary chat uses the real Brain entry and may not receive the
        # private earlier reply as context, even after the session reopens.
        self.session("İki artı iki kaç eder?\n", {"reply": "4"})

        async def clock(hub, profile, context, catalog, *, route, **_):
            self.assertNotIn("turkuaz", str([turn.reply for turn in context.model_history]))
            decision = BrainDecision(context.request, DecisionKind.TASK, "Yerel saat",
                relation=GoalRelation.NEW, task_shape=TaskShape.DIRECT,
                action=ActionProposal("clock.read", (Argument("zone", "local"),)))
            # Even if an adapter supplies irrelevant provenance, deterministic
            # Core presentation is not model text or its dependency.
            return BrainTurn(decision, 20, route.provider_id, route.model_id, (source,))

        output = io.StringIO()
        with patch("sys.stdin", io.StringIO("Yerel saati söyleyebilir misin?\n")), redirect_stdout(output), patch(
                "jarvis.__main__.brain_decide", new=clock):
            self.assertEqual(text_session(self.profile, perf_counter(), hub=self.hub,
                             route=self.primary, conversation_id=self.conversation), 0)
        self.assertIn("clock.read; gözlenen=", output.getvalue())
        before = self.memory.history(self.conversation)
        self.assertEqual(self.memory.delete_knowledge_source("sentetik kart"), 1)
        after = Memory(self.profile).history(self.conversation)
        self.assertIsNone(after[0].reply)
        self.assertIn("4", after[1].reply)
        self.assertEqual(after[1:], before[1:])
        self.assertIn("clock.read; gözlenen=", after[2].reply)

    def test_direct_memory_question_skips_broad_scan_even_when_allowed(self):
        self.memory.set_knowledge("salon perdesi rengi", "DIRECT_FIXTURE_951",
                                  source="fixture", updated_at=datetime.now(timezone.utc))
        decision = {"memory_question": True,
                    "memory_target": {"label": "salon perdesi rengi",
                                      "mention": "salon perdesinin rengini"}}
        with patch.object(Memory, "_recall", autospec=True, return_value=((), (), ())) as scan:
            out = self.session("Salon perdesinin rengini hatırlat.\nSelam.\n",
                               decision, {"reply": "Merhaba"}, allow_remote_recall=True)
        self.assertIn("DIRECT_FIXTURE_951", out)
        self.assertIn("Merhaba", out)
        scan.assert_not_called()

    def test_on_demand_recall_respects_deletion_during_first_decision(self):
        entry = self.memory.set_knowledge("renk", "FORGOTTEN_FIXTURE_781",
                                          source="fixture", updated_at=datetime.now(timezone.utc))
        generate = self.generate
        calls = []

        async def forget_before_decision(route, call, **kwargs):
            reply = await generate(route, call, **kwargs)
            calls.append(call)
            self.assertTrue(self.memory.delete_knowledge(entry.key, expected_version=entry.version))
            return reply

        with patch.object(self, "generate", forget_before_decision):
            out = self.session("Hatırladığın bilgilerle yanıt ver.\n",
                               {"reply": "İlk yanıt", "recall_context": True},
                               allow_remote_recall=True)
        self.assertIn("İlk yanıt", out)
        self.assertNotIn(entry.value, out)
        self.assertEqual(len(calls), 1)
        self.assertNotIn(entry.value, "\n".join(message.text for message in calls[0].messages))

    def test_forget_with_local_recall_restores_original_and_excludes_forgotten_fact(self):
        route = ModelRoute("local-test", "brain", ModelAccess.LOCAL)
        self.memory.set_knowledge("renk", "turkuaz", source="sentetik kart",
                                  updated_at=datetime.now(timezone.utc))
        captured = []
        expected = [
            ("decision", "4"),
            ("selector", {"ids": ["knowledge:0"]}),
            ("enrichment", {"reply": "Sonuç dört."}),
            ("decision", "Bu bilgi elimde yok."),
        ]

        class LocalModel:
            async def generate(self, route, call, *, credential):
                kind, content = expected.pop(0)
                prompt = "\n".join(message.text for message in call.messages)
                captured.append((kind, prompt))
                if kind == "decision":
                    content = dict(schema_version=1, kind="brain_decision",
                        payload=dict(kind="chat", intent="sohbet", relation="new",
                                     task_shape=None, memory_question=False, recall_context=(content == "4"),
                                     domain_id=None, expert_id=None,
                                     references=[], missing_fields=[], action=None, reply=content))
                return ModelReply(route.model_id, json.dumps(content))

        hub = ProviderHub((ProviderBinding(route, LocalModel(), (ModelClass.BRAIN,)),))

        def run(text):
            output = io.StringIO()
            with patch("sys.stdin", io.StringIO(text + "\n")), redirect_stdout(output):
                self.assertEqual(text_session(self.profile, perf_counter(), hub=hub, route=route,
                                             conversation_id=self.conversation), 0)
            return output.getvalue()

        self.assertIn("Sonuç dört.", run("İki artı iki kaç eder?"))
        self.assertNotIn("turkuaz", captured[0][1])
        self.assertTrue(all("turkuaz" in prompt for _, prompt in captured[1:3]))
        self.assertEqual(self.memory.delete_knowledge_source("sentetik kart"), 1)
        restored = Memory(self.profile).history(self.conversation)[0]
        self.assertTrue((restored.reply or "").endswith("4"))
        self.assertIn("Bu bilgi elimde yok.", run("Hafızadaki rengim ne?"))
        self.assertEqual(expected, [])
        self.assertNotIn("turkuaz", captured[-1][1])
        self.assertNotIn("Sonuç dört.", captured[-1][1])

    def test_two_independent_turns_keep_actual_provider(self):
        self.session("Merhaba\nBir renk söyle\n", {}, {"reply": "Mavi"})
        turns = self.memory.history(self.conversation)
        self.assertTrue(turns[0].reply.endswith("Merhaba"))
        self.assertTrue(turns[1].reply.endswith("Mavi"))
        self.assertTrue(all((t.reply_provider, t.reply_model) == ("second", "two") for t in turns))
        self.assertIsNone(self.memory.open_question(self.conversation))

    def test_pending_question_cannot_swallow_an_independent_turn(self):
        now = datetime.now(timezone.utc)
        origin = RequestOrigin(uuid4().hex, "local", self.profile.root.name, RequestSource.TEXT)
        request = origin.create(uuid4().hex, now, text="Hangisi?")
        self.memory.record_request(self.conversation, request, origin=origin)
        pending = self.memory.ask(self.conversation, request.request_id,
                                  reference_kind="last_output", asked_at=now)
        self.session("Selam\n", {})
        self.assertEqual(self.memory.open_question(self.conversation), pending)

    def test_invalid_model_decision_is_not_a_user_clarification(self):
        now = datetime.now(timezone.utc)
        origin = RequestOrigin(uuid4().hex, "local", self.profile.root.name, RequestSource.TEXT)
        request = origin.create(uuid4().hex, now, text="Hangisi?")
        self.memory.record_request(self.conversation, request, origin=origin)
        pending = self.memory.ask(self.conversation, request.request_id,
                                  reference_kind="last_output", asked_at=now)
        output = self.session("Yeni bir konu\nSelam\n",
                              {"kind": "invalid"}, {"kind": "invalid"}, {})
        self.assertIn("Model geçerli bir karar üretemedi. Bu istek için işlem yapılmadı.", output)
        self.assertNotIn("Soruyu daha açık", output)
        self.assertEqual(self.memory.open_question(self.conversation), pending)
        self.assertTrue(self.memory.history(self.conversation)[-1].reply.endswith("Merhaba"))


    def test_task_never_displays_or_stores_an_unverified_success(self):
        for reply in (None, "Bitti, gönderdim."):
            output = self.session("Bildirimi ilet\n",
                                  dict(kind="task", task_shape="direct", reply=reply))
            self.assertIn("Yürütülmedi", output)
            self.assertNotIn("Bitti", output)
            self.assertNotIn("Bitti", self.memory.history(self.conversation)[-1].reply or "")

    def test_reference_question_requires_an_actual_gap(self):
        output = self.session("Selam\nBunu özetle\nBaşka bir konu\n", {},
                              dict(kind="task", missing_fields=["reference"]), {})
        self.assertEqual(output.count("Hangi önceki yanıtı"), 1)
        self.assertIn("Model yanıtı, işlem yürütülmedi", output)
        turns = self.memory.history(self.conversation)
        self.assertEqual(self.memory.open_question(self.conversation).request_id,
                         turns[1].request.request_id)
        self.assertTrue(turns[-1].reply.endswith("Merhaba"))

    def test_only_related_observed_selection_closes_the_question(self):
        self.session("Bir renk söyle\nBaşka renk\nBunu açıkla\n",
                     {"reply": "Mavi"}, {"reply": "Yeşil"},
                     dict(kind="task", missing_fields=["reference"]))
        first = self.memory.history(self.conversation)[0]
        selected = [{"kind": "last_output", "reference_id": first.request.request_id}]
        self.session("Başka bir konu\n", dict(references=selected), allow_remote_recall=True)
        self.assertIsNotNone(self.memory.open_question(self.conversation))
        recent = self.memory.history(self.conversation)[-1].request.request_id
        rejected = self.session("Önceki sorum için onu kastettim\n",
                                dict(relation="continue", references=[
                                    {"kind": "last_output", "reference_id": recent}]), allow_remote_recall=True)
        self.assertNotIn("Kaynak: resolved", rejected)
        self.assertIn("Hangi önceki yanıtı", rejected)
        self.assertIsNotNone(self.memory.open_question(self.conversation))
        output = self.session("Önceki sorum için ilk yanıtı kastettim\n",
                              dict(relation="continue", references=selected), allow_remote_recall=True)
        self.assertIn("Kaynak: resolved", output)
        self.assertIsNone(self.memory.open_question(self.conversation))

    def test_pending_question_keeps_original_sources_after_many_unrelated_turns(self):
        self.session("Bir renk söyle\nBaşka renk\nBunu açıkla\n",
                     {"reply": "Mavi"}, {"reply": "Yeşil"},
                     dict(kind="task", missing_fields=["reference"]))
        first = self.memory.history(self.conversation)[0]
        selected = [{"kind": "last_output", "reference_id": first.request.request_id}]
        # More than both the model and old default history limits.
        self.session("Başka konu\n" * 24, *({} for _ in range(24)))
        recent = self.memory.history(self.conversation)[-1].request.request_id
        rejected = self.session("Önceki sorum için bunu kastettim\n",
                                dict(relation="continue", references=[
                                    {"kind": "last_output", "reference_id": recent}]), allow_remote_recall=True)
        self.assertIn("Hangi önceki yanıtı", rejected)
        self.assertIsNotNone(self.memory.open_question(self.conversation))
        output = self.session("İlk renk yanıtını kastettim\n",
                              dict(relation="continue", references=selected), allow_remote_recall=True)
        self.assertIn("Kaynak: resolved", output)
        self.assertIsNone(self.memory.open_question(self.conversation))

    def test_unresolved_task_asks_without_repeating_a_claim_of_success(self):
        output = self.session("Taşı, hayır taşıma\n",
                              dict(kind="task", task_shape="direct", missing_fields=["işlem"],
                                   reply="Taşıdım."))
        self.assertIn("işlem", output)
        self.assertIn("?", output)
        self.assertNotIn("Taşıdım", output)

    def test_non_task_model_text_has_no_execution_status_in_history(self):
        for kind in ("chat", "explanation", "audit"):
            with self.subTest(kind=kind):
                output = self.session("Ne oldu?\n", dict(kind=kind, reply="Dosyayı taşıdım."))
                saved = self.memory.history(self.conversation)[-1].reply
                self.assertTrue(saved.startswith("Model yanıtı, işlem yürütülmedi: "))
                self.assertIn(saved, output)
