"""Exercise the real module entry and Windows profile ownership."""

import asyncio
import json
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from io import StringIO
import os
import queue
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jarvis.__main__ import text_session
from jarvis.brain import BrainTurn
from jarvis.capability import CapabilityHub
from jarvis.level_evidence import _literal_percent
from jarvis.decision import BrainDecision, DecisionKind

from jarvis.recall.memory import Memory
from jarvis.paths import ProfilePaths
from jarvis.providers.provider import ModelAccess, ModelRoute


@unittest.skipUnless(sys.platform == "win32", "Real Windows application tests")
class ApplicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = dict(os.environ, LOCALAPPDATA=self.temp.name, PYTHONIOENCODING="utf-8")
        self.root = Path(self.temp.name) / "Jarvis-V3" / "development" / "profiles" / "default"
        self.command = [sys.executable, "-m", "jarvis"]

    def run_app(self, text="", env=None):
        return subprocess.run(self.command, input=text, capture_output=True,
                              text=True, encoding="utf-8", timeout=20,
                              env=self.env if env is None else env)

    def records(self):
        return [json.loads(line) for line in
                (self.root / "logs" / "events.jsonl").read_text(encoding="utf-8").splitlines()]


    def test_control_process_exit_and_restart_delivers_once_without_reapplying(self):
        # Only the physical endpoint is replaced. CLI, profile lock, authorization,
        # WindowsWorker read-back, SQLite and recovery run on their normal paths.
        child = r"""
import os, sys
from pathlib import Path
from jarvis import __main__ as app
from jarvis.windows_device import Level

phase, location = sys.argv[1:]
path = Path(location)
class FilePanel:
    def read_level(self, key):
        return Level(str(path), int(path.read_text().splitlines()[-1]) if path.exists() else 10)
    def write_level(self, key, target, value):
        assert key in ("pc.set_brightness", "pc.set_volume") and target == str(path)
        if phase == "before":
            os._exit(41)
        with path.open("a") as out:
            out.write(str(value) + "\n")
            out.flush()
            os.fsync(out.fileno())
        if phase in ("after", "reflex"):
            os._exit(41)

app.WindowsDevice = FilePanel
sys.argv = ["jarvis"]
if phase != "restart":
    if phase != "reflex":
        sys.argv.extend(["--control", "pc.set_brightness", "45"])
    original = app.GoalCore.finish_direct
    def finish(*args):
        state = original(*args)
        assert state.lifecycle.value == "succeeded"
        os._exit(41)
    app.GoalCore.finish_direct = finish
raise SystemExit(app.main())
"""
        for phase in ("before", "after", "commit", "reflex"):
            with self.subTest(phase=phase):
                root = Path(self.temp.name) / phase
                panel = root / "panel"
                env = dict(self.env, LOCALAPPDATA=str(root))

                def run(mode):
                    return subprocess.run([sys.executable, "-c", child, mode, str(panel)],
                                          input="Sesi 45 yap\n" if mode == "reflex" else "",
                                          capture_output=True, encoding="utf-8",
                                          env=env, timeout=20)

                crashed = run(phase)
                self.assertEqual(crashed.returncode, 41, crashed.stderr)
                restarted = run("restart")
                self.assertEqual(restarted.returncode, 0, restarted.stderr)
                self.assertEqual(restarted.stdout.count("1/1 adım doğrulandı"), int(phase == "commit"))
                self.assertEqual("Doğrulanan sonuç: 45." in restarted.stdout, phase == "commit")
                self.assertEqual("sonuç bilinmiyor" in restarted.stdout, phase != "commit")
                self.assertEqual("eşleşen güncel durum" in restarted.stdout, phase in ("after", "reflex"))
                again = run("restart")
                self.assertEqual(again.returncode, 0, again.stderr)
                self.assertNotIn("adım doğrulandı", again.stdout)
                self.assertEqual(panel.read_text().splitlines() if panel.exists() else [],
                                 [] if phase == "before" else ["45"])

    def test_typed_control_clock_runs_at_real_cli_without_model(self):
        result = subprocess.run(
            self.command + ["--control", "clock.read", "local"], input="",
            capture_output=True, text=True, encoding="utf-8", timeout=20, env=self.env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r"clock\.read; gözlenen=\d{2}:\d{2}:\d{2}")
        events = self.records()
        steps = [event for event in events if event["event"] in
                 {"request.received", "core.verdict", "worker.result"}]
        self.assertEqual([event["event"] for event in steps],
                         ["request.received", "core.verdict", "worker.result"])
        self.assertEqual({event["source"] for event in steps}, {"ui"})
        self.assertEqual(len({event["request_id"] for event in steps}), 1)
        self.assertTrue(all(not event["event"].startswith(("brain.", "model."))
                            for event in events))

    def test_direct_unadmitted_claim_never_reports_success(self):
        from jarvis.__main__ import main
        from jarvis.windows_worker import WindowsWorker
        from jarvis.windows_device import Level

        async def skip_admission(worker, auth, admit):
            # An adapter can observe the requested value without entering the effect fence.
            return worker._perform(auth, threading.Event(), auth.correlation)

        stdout = StringIO()
        with patch.dict(os.environ, {"LOCALAPPDATA": self.temp.name}), redirect_stdout(stdout), \
                patch("sys.argv", ["jarvis", "--control", "pc.set_brightness", "45"]), \
                patch("jarvis.__main__.WindowsDevice") as device, \
                patch.object(WindowsWorker, "run_guarded", skip_admission):
            device.return_value.read_level.return_value = Level("panel", 45)
            self.assertEqual(main(), 1)
            device.return_value.write_level.assert_not_called()
        self.assertNotIn("Yapıldı", stdout.getvalue())
        self.assertEqual(self.records()[-1]["status"], "error")

    def test_typed_control_fails_when_windows_does_not_verify_the_effect(self):
        from jarvis.__main__ import main
        from jarvis.windows_device import Level

        stdout = StringIO()
        stderr = StringIO()
        with patch.dict(os.environ, {"LOCALAPPDATA": self.temp.name}), redirect_stdout(stdout), redirect_stderr(stderr), \
                patch("sys.argv", ["jarvis", "--control", "pc.set_brightness", "45"]), \
                patch("jarvis.__main__.WindowsDevice") as device, \
                patch("jarvis.__main__.brain_decide") as model, \
                patch.object(CapabilityHub, "validate", autospec=True,
                             side_effect=CapabilityHub.validate) as check:
            device.return_value.read_level.side_effect = [Level("panel", 22), Level("other", 45)]
            self.assertEqual(main(), 1)
            device.return_value.write_level.assert_called_once_with("pc.set_brightness", "panel", 45)
            model.assert_not_called()
            self.assertEqual(check.call_count, 1)
        self.assertIn("etki belirsiz", stdout.getvalue())
        self.assertNotIn("gözlenen=45", stdout.getvalue())
        self.assertEqual(stderr.getvalue(), "")
        self.assertEqual(self.records()[-1]["status"], "error")

    def test_typed_control_has_no_fallback_to_text_or_other_capabilities(self):
        cases = (["--control", "pc.set_volume", "1_0"],
                 ["--control", "pc.set_brightness", "101"],
                 ["--control", "pc.open_app", "notepad"],
                 ["--control", "mail.send", "anything"],
                 ["--control", "clock.read", "local", "--list-conversations"],
                 ["--cont", "clock.read", "local"])
        for args in cases:
            with self.subTest(args=args):
                result = subprocess.run(
                    self.command + args, input="", capture_output=True,
                    text=True, encoding="utf-8", timeout=20, env=self.env,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("Yapıldı:", result.stdout)
        result = self.run_app("--control clock.read local\n")
        self.assertNotIn("Yapıldı:", result.stdout)
        self.assertNotIn("worker.result", [event["event"] for event in self.records()])

    def test_clear_local_text_level_runs_without_reasking(self):
        with patch("jarvis.level_evidence._literal_percent", wraps=_literal_percent) as scan:
            stdout, writes, calls = self._exercise_natural_level(terminal=True)
        self.assertEqual(scan.call_count, 1)
        self.assertEqual(calls, ["Ekranı 45 yap ama sesi değiştirme."])
        self.assertEqual(writes, [("pc.set_brightness", "panel", 45)])
        self.assertEqual(stdout.count("pc.set_brightness; gözlenen=45"), 1)
        self.assertNotIn("Uygula", stdout)
        self.assertNotIn("Sahte başarı", stdout)

    def test_natural_level_does_not_run_off_terminal_or_with_unverified_model(self):
        for terminal, provider, level, shape in (
                (False, "gemini", 45, "direct"), (True, "other", 45, "direct"),
                (True, "gemini", 54, "direct"), (True, "gemini", 45, "batch")):
            with self.subTest(terminal=terminal, provider=provider, level=level, shape=shape):
                _, writes, _ = self._exercise_natural_level(terminal=terminal, provider=provider,
                                                             level=level, shape=shape)
                self.assertEqual(writes, [])

    def test_preferred_gemini_does_not_grant_experimental_direct_effect(self):
        _, writes, _ = self._exercise_natural_level(terminal=True, allow_direct_model=False)
        self.assertEqual(writes, [])

    def _exercise_natural_level(self, *, terminal, provider="gemini", level=45, shape="direct",
                                allow_direct_model=True):
        from jarvis.decision import ActionProposal, Argument, GoalRelation, LocalEffect, TaskShape
        from jarvis.windows_device import Level

        phrase = "Ekranı 45 yap ama sesi değiştirme."
        route = ModelRoute(provider, "gemini-3.5-flash-lite", ModelAccess.FREE_REMOTE)
        stdin = StringIO(phrase + "\n")
        stdin.isatty = lambda: terminal
        stdout = StringIO()
        calls = []
        writes = []
        current = Level("panel", 22)

        async def answer(hub, profile, context, catalog, **kwargs):
            calls.append(context.request.text)
            action = ActionProposal("pc.set_brightness", (Argument("level", level),))
            decision = BrainDecision(context.request, DecisionKind.TASK, "tek ayar",
                                     relation=GoalRelation.NEW, task_shape=TaskShape(shape),
                                     action=action if shape == "direct" else None,
                                     reply="Sahte başarı",
                                     local_effect=LocalEffect("screen", "set", level))
            return BrainTurn(decision, 1, provider, route.model_id)

        def change(key, target, value):
            nonlocal current
            writes.append((key, target, value))
            current = Level(target, value)

        from jarvis.plan_model import PlanUnavailable
        with tempfile.TemporaryDirectory() as root, patch("sys.stdin", stdin), \
                redirect_stdout(stdout), patch("jarvis.__main__.brain_decide", answer), \
                patch("jarvis.__main__.propose_plan", side_effect=PlanUnavailable("fixture_no_planner")), \
                patch("jarvis.__main__.WindowsDevice") as canonical:
            canonical.return_value.read_level.side_effect = lambda _: current
            canonical.return_value.write_level.side_effect = change
            self.assertEqual(text_session(ProfilePaths(Path(root) / "local"), 0,
                                          hub=None, route=route, allow_direct_model=allow_direct_model), 0)
        return stdout.getvalue(), writes, calls

    def test_empty_input_closes_cleanly(self):
        result = self.run_app()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Yazılı giriş açık", result.stdout)
        self.assertIn("Kapatıldı", result.stdout)
        self.assertEqual([item["event"] for item in self.records()],
                         ["application.started", "application.stopped"])

    def test_real_input_is_correlated_but_never_logged_or_echoed(self):
        secret = "özel kullanıcı içeriği 7f83a1"
        result = self.run_app(secret + "\n\nikinci istek\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        events = self.records()
        requests = [event for event in events if event["event"] == "request.received"]
        self.assertEqual(len(requests), 2)
        self.assertEqual(len({event["request_id"] for event in requests}), 2)
        self.assertEqual(len({event["session_id"] for event in events}), 1)
        for event in requests:
            self.assertEqual(event["status"], "ok")
            self.assertEqual(event["source"], "text")
            self.assertGreaterEqual(event["duration_ms"], 0)
        self.assertIn("credential_missing", result.stdout)
        self.assertNotIn("model.attempt", [event["event"] for event in events])
        self.assertNotIn(secret, result.stdout + result.stderr + json.dumps(events, ensure_ascii=False))
        self.assertNotIn("ikinci istek", json.dumps(events, ensure_ascii=False))

    def test_clock_and_date_reach_worker_without_model(self):
        result = self.run_app("Sus\nSaat kaç?\nTarih ne\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        events = self.records()
        received = [event for event in events if event["event"] == "request.received"]
        expected_ids = [event["request_id"] for event in received]
        self.assertEqual([event["status"] for event in received], ["ok"] * 3)
        self.assertEqual([event["request_id"] for event in events if event["event"] == "reflex.matched"],
                         expected_ids)
        verdicts = [event for event in events if event["event"] == "core.verdict"]
        self.assertEqual([event["request_id"] for event in verdicts], expected_ids[1:])
        self.assertEqual([event["error_code"] for event in verdicts], ["core.authorized"] * 2)
        self.assertFalse(any(event["event"].startswith(("model.", "brain.")) for event in events))
        self.assertIn("JARVIS ses çıkışı kullanılamıyor.", result.stdout)
        self.assertRegex(result.stdout, r"clock.read; gözlenen=\d\d:\d\d:\d\d")
        self.assertRegex(result.stdout, r"date.read; gözlenen=\d{4}-\d\d-\d\d")
        memory = Memory(ProfilePaths(self.root))
        conversation, = memory.conversations()
        reopened = subprocess.run(
            self.command + ["--show-conversation", conversation], input="",
            capture_output=True, text=True, encoding="utf-8", timeout=20, env=self.env,
        )
        self.assertEqual(reopened.returncode, 0, reopened.stderr)
        replies = [json.loads(line) for line in reopened.stdout.splitlines()]
        self.assertEqual([row["request_id"] for row in replies], expected_ids)
        self.assertEqual(replies[0]["reply"], "JARVIS ses çıkışı kullanılamıyor.")
        for row in replies:
            self.assertIn("JARVIS: " + row["reply"], result.stdout)
            self.assertIsNone(row["reply_provider"])
            self.assertIsNone(row["reply_model"])
        accepted = [e["request_id"] for e in events
                    if e["event"] == "worker.result" and e["status"] == "ok"]
        self.assertEqual(accepted, expected_ids[1:])

    def test_slow_windows_operation_announces_once_and_never_claims_failed_effect(self):
        from jarvis.windows_worker import WindowsWorker
        from jarvis.runtime import EffectState, ResultStatus, RuntimeProblem, WorkerResult

        original_run = WindowsWorker.run

        async def worker_run(worker, authorization, *, correlation):
            action = authorization.proposal
            if action.capability_id == "date.read":
                return await original_run(worker, authorization, correlation=correlation)
            await asyncio.sleep(0.04)
            return WorkerResult(correlation, action.capability_id, ResultStatus.FAILED,
                                EffectState.NONE, arguments=action.arguments,
                                problem=RuntimeProblem("windows_read_failed"))

        supplied = StringIO("Tarih ne\nSaat kaç?\n")
        stdout = StringIO()
        with patch("sys.stdin", supplied), redirect_stdout(stdout), \
                patch.object(WindowsWorker, "run", new=worker_run), \
                patch("jarvis.__main__._WINDOWS_WAIT_NOTICE_SECONDS", 0.005, create=True):
            self.assertEqual(text_session(ProfilePaths(self.root), 0, hub=None), 0)

        output = stdout.getvalue()
        notice = "Windows yanıtını bekliyorum."
        self.assertEqual(output.count(notice), 1)
        self.assertLess(output.index("date.read; gözlenen="), output.index(notice))
        self.assertLess(output.index(notice), output.index("Tamamlanma kanıtlanmadı"))
        self.assertNotIn("Yapıldı: clock.read", output)
        self.assertEqual([e["status"] for e in self.records() if e["event"] == "worker.result"],
                         ["ok", "error"])

    def test_reflex_duration_excludes_log_delay_and_windows_time(self):
        from jarvis.__main__ import write_event
        from jarvis.reflex import propose_reflex
        from jarvis.windows_worker import WindowsWorker
        original_run = WindowsWorker.run

        now = 1.0

        def fake_match(request):
            nonlocal now
            now += 0.002
            return propose_reflex(request)

        def timed_log(log, event):
            nonlocal now
            write_event(log, event)
            if event.event == "request.received":
                now += 3.0

        async def worker_run(worker, authorization, *, correlation):
            nonlocal now
            now += 0.030
            return await original_run(worker, authorization, correlation=correlation)

        with patch("sys.stdin", StringIO("Saat kaç?\n")), redirect_stdout(StringIO()), \
                patch("jarvis.__main__.perf_counter", new=lambda: now), \
                patch("jarvis.__main__.propose_reflex", new=fake_match), \
                patch("jarvis.__main__.write_event", new=timed_log), \
                patch.object(WindowsWorker, "run", new=worker_run):
            self.assertEqual(text_session(ProfilePaths(self.root), 0, hub=None), 0)

        events = {event["event"]: event for event in self.records()}
        self.assertEqual(events["reflex.matched"]["duration_ms"], 2.0)
        self.assertEqual(events["worker.result"]["duration_ms"], 30.0)
        self.assertFalse(any(event.startswith("model.") for event in events))

    def test_interrupt_reports_unverified_windows_outcome_not_muting(self):
        from jarvis.windows_worker import WindowsWorker

        async def interrupt(worker, authorization, *, correlation):
            raise KeyboardInterrupt

        stdout = StringIO()
        with patch("sys.stdin", StringIO("Saat kaç?\n")), redirect_stdout(stdout), \
                patch.object(WindowsWorker, "run", new=interrupt):
            self.assertEqual(text_session(ProfilePaths(self.root), 0, hub=None), 130)
        self.assertIn("Bekleme durdu. Windows işleminin sonucu doğrulanmadı.", stdout.getvalue())
        self.assertNotIn("Yapıldı:", stdout.getvalue())
        self.assertEqual([e["status"] for e in self.records() if e["event"] == "worker.cancelled"],
                         ["cancelled"])

    def test_exact_volume_reports_only_verified_readback(self):
        from jarvis.windows_device import Level, WindowsDevice

        stdout = StringIO()
        with patch("sys.stdin", StringIO("Sesi 20 yap\nSesi 25 yap\n")), redirect_stdout(stdout), \
                patch.object(WindowsDevice, "read_level", side_effect=[
                    Level("speakers", 40), Level("speakers", 20),
                    Level("speakers", 20), Level("headset", 25)]), \
                patch.object(WindowsDevice, "write_level"):
            self.assertEqual(text_session(ProfilePaths(self.root), 0, hub=None), 0)
        self.assertIn("pc.set_volume; gözlenen=20", stdout.getvalue())
        self.assertEqual(stdout.getvalue().count("Yapıldı:"), 1)
        self.assertIn("Sonuç kabul edilmedi", stdout.getvalue())
        events = self.records()
        self.assertEqual([e["status"] for e in events if e["event"] == "worker.result"],
                         ["ok", "error"])
        self.assertNotIn("Sesi 20 yap", stdout.getvalue() + json.dumps(events, ensure_ascii=False))
        from jarvis.core_goals import GoalCore
        from jarvis.request import RequestOrigin, RequestSource
        profile = ProfilePaths(self.root)
        memory = Memory(profile)
        conversation, = memory.conversations()
        request = memory.history(conversation)[0].request
        origin = RequestOrigin(request.session_id, request.owner_id, request.profile_id, RequestSource.TEXT)
        core = GoalCore(profile)
        self.assertEqual(core.cards(conversation, request, origin=origin), ())
        self.assertEqual(core.observe(conversation, request, origin=origin).cards, ())
        effect, = core.effect_records(request.request_id, conversation, request, origin=origin)
        self.assertIsNotNone(effect.receipt)

    def test_non_exact_reflex_keeps_brain_route(self):
        result = subprocess.run(
            [*self.command, "--provider", "groq", "--model", "openai/gpt-oss-20b"],
            input="Sesi kapatma\n\"sus\" ne demek?\nSaat kaç ve Chrome'u aç\nSesi 101 yap\n",
            capture_output=True, text=True, encoding="utf-8", timeout=20, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        events = self.records()
        self.assertNotIn("reflex.matched", [event["event"] for event in events])
        self.assertEqual(
            [event["error_code"] for event in events if event["event"] == "model.blocked"],
            ["credential_missing"] * 4)

    def test_reflex_does_not_open_configured_model_or_consume_brain_fallback(self):
        calls = []

        async def answer(hub, profile, context, catalog, *, route, allow_alternative, allow_remote_recall, lookup_record, load_recall, on_event):
            calls.append(context.request.text)
            return BrainTurn(BrainDecision(
                context.request, DecisionKind.CHAT, "chat", reply="Anladım."), 0,
                             route.provider_id, route.model_id)

        stdout = StringIO()
        route = ModelRoute("fake", "model", ModelAccess.FREE_REMOTE)
        with patch("sys.stdin", StringIO("Sus\nSesi kapatma\n")), redirect_stdout(stdout), \
                patch("jarvis.__main__.brain_decide", new=answer):
            result = text_session(ProfilePaths(self.root), 0, hub=None, route=route)
        self.assertEqual(result, 0)
        self.assertEqual(calls, ["Sesi kapatma"])
        self.assertIn("JARVIS ses çıkışı kullanılamıyor.", stdout.getvalue())
        self.assertIn("Anladım.", stdout.getvalue())

    def test_typed_foreground_write_reads_text_from_stdin_without_storing_it(self):
        from jarvis.__main__ import main
        from jarvis.windows_worker import WindowsWorker

        visible = {entry.entry_id for entry in WindowsWorker.catalog.cards()}
        self.assertTrue(visible.isdisjoint({
            "pc.identify_foreground_field", "pc.write_foreground_field",
            "pc.identify_foreground_item", "pc.select_foreground_item",
        }))
        written = []
        text = "Sentetik \u0130stanbul 731"

        def write(binding, value, *, admit):
            self.assertEqual(binding, "a" * 64 + ":fixture-field")
            self.assertTrue(admit("fixture:bound-window-field"))
            written.append(value)
            return "fixture:bound-window-field"

        out = StringIO()
        with patch.dict(os.environ, {"LOCALAPPDATA": self.temp.name}), redirect_stdout(out), \
                patch("sys.stdin", StringIO(text + "\n")), \
                patch("sys.argv", ["jarvis", "--control", "pc.write_foreground_field",
                                   "a" * 64 + ":fixture-field"]), \
                patch("jarvis.windows_worker.desktop_effect_reservation", side_effect=lambda: nullcontext(True)), \
                patch("jarvis.__main__.WindowsDevice") as device:
            device.return_value.write_foreground_field.side_effect = write
            self.assertEqual(main(), 0)
        self.assertEqual(written, [text])
        self.assertNotIn(text, out.getvalue())
        for file in self.root.rglob("*"):
            if file.is_file():
                raw = file.read_bytes()
                self.assertNotIn(text.encode("utf-8"), raw)
                self.assertNotIn(text.encode("utf-16-le"), raw)


    def test_typed_foreground_selection_requires_live_admission_and_verified_result(self):
        from jarvis.__main__ import main
        from jarvis.core_goals import GoalCore

        for switched in (False, True):
            with self.subTest(switched=switched), tempfile.TemporaryDirectory() as isolated:
                out = StringIO()
                target = "fixture:bound-window-item"
                admitted = []
                originals = GoalCore.admit_direct

                def gate(core, auth, conversation, endpoint):
                    admitted.append(endpoint)
                    return originals(core, auth, conversation, endpoint)

                def choose(item, *, admit):
                    self.assertEqual(item, "a" * 64 + ":fixture-item")
                    self.assertTrue(admit(target))
                    if switched:
                        raise OSError("focus changed after admission")
                    return target

                with patch.dict(os.environ, {"LOCALAPPDATA": isolated}), redirect_stdout(out), \
                        patch("sys.argv", ["jarvis", "--control", "pc.select_foreground_item", "a" * 64 + ":fixture-item"]), \
                        patch("jarvis.windows_worker.desktop_effect_reservation", side_effect=lambda: nullcontext(True)), \
                patch("jarvis.__main__.WindowsDevice") as device, \
                        patch.object(GoalCore, "admit_direct", new=gate):
                    device.return_value.select_foreground_item.side_effect = choose
                    self.assertEqual(main(), 1 if switched else 0)
                    device.return_value.select_foreground_item.assert_called_once()
                self.assertEqual(admitted, [target])
                self.assertEqual("pc.select_foreground_item; g\u00f6zlenen=True" in out.getvalue(), not switched)


    def test_typed_foreground_expand_requires_verified_menu_state(self):
        from jarvis.__main__ import main
        from jarvis.windows_worker import WindowsWorker

        key = "pc.expand_foreground_menu"
        identify = "pc.identify_foreground_menu"
        binding = "1000." + "a" * 64 + ":fixture-menu"
        cards = {entry.entry_id for entry in WindowsWorker.catalog.cards()}
        self.assertTrue(cards.isdisjoint({key, identify}))
        for outcome in ("verified", "uncertain", "not_admitted"):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as isolated:
                out = StringIO()
                target = "fixture:bound-window-menu"

                def expand(value, *, admit):
                    self.assertEqual(value, binding)
                    if outcome == "not_admitted":
                        return target
                    self.assertTrue(admit(target))
                    if outcome == "uncertain":
                        raise OSError("menu state unchanged")
                    return target

                with patch.dict(os.environ, {"LOCALAPPDATA": isolated}), redirect_stdout(out), \
                        patch("sys.argv", ["jarvis", "--control", key, binding]), \
                        patch("jarvis.windows_worker.desktop_effect_reservation",
                              side_effect=lambda: nullcontext(True)), \
                        patch("jarvis.__main__.WindowsDevice") as device:
                    device.return_value.expand_foreground_menu.side_effect = expand
                    self.assertEqual(main(), 0 if outcome == "verified" else 1)
                    device.return_value.expand_foreground_menu.assert_called_once()
                self.assertEqual(key + "; g\u00f6zlenen=True" in out.getvalue(), outcome == "verified")

    def test_typed_checkbox_requires_live_admission_and_observed_state(self):
        from jarvis.__main__ import main
        from jarvis.windows_worker import WindowsWorker

        key = "pc.check_foreground_box"
        self.assertTrue({e.entry_id for e in WindowsWorker.catalog.cards()}.isdisjoint(
            {key, "pc.identify_foreground_box"}))
        binding = "1000." + "a" * 64 + ":fixture-box"
        for verified in (True, False):
            with self.subTest(key=key, verified=verified), tempfile.TemporaryDirectory() as isolated:
                out = StringIO()

                def check(value, *, admit):
                    self.assertEqual(value, binding)
                    target = "fixture:bound-checkbox"
                    self.assertTrue(admit(target))
                    self.assertFalse(admit(target))
                    if not verified:
                        raise OSError("checkbox state not observed")
                    return target

                with patch.dict(os.environ, {"LOCALAPPDATA": isolated}), redirect_stdout(out), \
                        patch("sys.argv", ["jarvis", "--control", key, binding]), \
                        patch("jarvis.windows_worker.desktop_effect_reservation",
                              side_effect=lambda: nullcontext(True)), \
                        patch("jarvis.__main__.WindowsDevice") as device:
                    device.return_value.check_foreground_box.side_effect = check
                    self.assertEqual(main(), 0 if verified else 1)
                    device.return_value.check_foreground_box.assert_called_once()
                self.assertEqual(key + "; g\u00f6zlenen=True" in out.getvalue(), verified)

    def test_typed_form_never_reports_unverified_fields_or_persists_values(self):
        from jarvis.__main__ import main
        from jarvis.windows_worker import WindowsWorker

        key = "pc.write_foreground_form"
        values = ("Synthetic first 731", "Synthetic second 541")
        self.assertNotIn(key, {e.entry_id for e in WindowsWorker.catalog.cards()})
        binding = ("1000." + "a" * 64 + ":first", "1000." + "b" * 64 + ":second")

        for verified in (True, False):
            with self.subTest(verified=verified), tempfile.TemporaryDirectory() as isolated:
                out = StringIO()

                def fill(bindings, texts, *, admit):
                    self.assertEqual(bindings, binding)
                    self.assertEqual(texts, values)
                    target = "fixture:two-fields"
                    self.assertTrue(admit(target))
                    if not verified:
                        raise OSError("second field outcome unverified")
                    return target

                with patch.dict(os.environ, {"LOCALAPPDATA": isolated}), redirect_stdout(out), \
                        patch("sys.stdin", StringIO("\n".join(values) + "\n")), \
                        patch("sys.argv", ["jarvis", "--control", key, "|".join(binding)]), \
                        patch("jarvis.windows_worker.desktop_effect_reservation",
                              side_effect=lambda: nullcontext(True)), \
                        patch("jarvis.__main__.WindowsDevice") as device:
                    device.return_value.write_foreground_form.side_effect = fill
                    self.assertEqual(main(), 0 if verified else 1)
                self.assertEqual(key + "; g\u00f6zlenen=True" in out.getvalue(), verified)
                for text in values:
                    self.assertNotIn(text, out.getvalue())
                    for file in Path(isolated).rglob("*"):
                        if file.is_file():
                            raw = file.read_bytes()
                            self.assertNotIn(text.encode(), raw)
                            self.assertNotIn(text.encode("utf-16-le"), raw)

    def test_typed_field_copy_binds_both_endpoints_and_reports_only_verification(self):
        from jarvis.__main__ import main
        from jarvis.windows_worker import WindowsWorker

        key = "pc.copy_foreground_field"
        self.assertNotIn(key, {e.entry_id for e in WindowsWorker.catalog.cards()})
        bindings = ("1000." + "a" * 64 + ":source", "1000." + "b" * 64 + ":destination")

        for verified in (True, False):
            with self.subTest(verified=verified), tempfile.TemporaryDirectory() as isolated:
                out = StringIO()

                def copy(endpoints, *, admit):
                    self.assertEqual(endpoints, bindings)
                    target = "fixture:copy-source-and-destination"
                    self.assertTrue(admit(target))
                    if not verified:
                        raise OSError("destination not verified")
                    return target

                with patch.dict(os.environ, {"LOCALAPPDATA": isolated}), redirect_stdout(out), \
                        patch("sys.stdin", StringIO()), \
                        patch("sys.argv", ["jarvis", "--control", key, "|".join(bindings)]), \
                        patch("jarvis.windows_worker.desktop_effect_reservation",
                              side_effect=lambda: nullcontext(True)), \
                        patch("jarvis.__main__.WindowsDevice") as device:
                    device.return_value.copy_foreground_field.side_effect = copy
                    self.assertEqual(main(), 0 if verified else 1)
                self.assertEqual(key + "; g\u00f6zlenen=True" in out.getvalue(), verified)

    def test_typed_button_only_succeeds_with_bound_verified_result(self):
        from jarvis.__main__ import main
        from jarvis.windows_worker import WindowsWorker

        key = "pc.invoke_foreground_button"
        bindings = ("1000." + "a" * 64 + ":button", "1000." + "b" * 64 + ":result")
        self.assertNotIn(key, {entry.entry_id for entry in WindowsWorker.catalog.cards()})
        for verified in (True, False):
            with self.subTest(verified=verified), tempfile.TemporaryDirectory() as isolated:
                out = StringIO()

                def invoke(endpoints, expected, *, admit):
                    self.assertEqual(endpoints, bindings)
                    self.assertEqual(expected, "Synthetic 731")
                    endpoint = "fixture:button-and-result"
                    self.assertTrue(admit(endpoint))
                    if not verified:
                        raise OSError("no result change")
                    return endpoint

                with patch.dict(os.environ, {"LOCALAPPDATA": isolated}), redirect_stdout(out), \
                        patch("sys.stdin", StringIO("Synthetic 731\n")), \
                        patch("sys.argv", ["jarvis", "--control", key, "|".join(bindings)]), \
                        patch("jarvis.windows_worker.desktop_effect_reservation",
                              side_effect=lambda: nullcontext(True)), \
                        patch("jarvis.__main__.WindowsDevice") as device:
                    device.return_value.invoke_foreground_button.side_effect = invoke
                    self.assertEqual(main(), 0 if verified else 1)
                self.assertEqual(key + "; g\u00f6zlenen=True" in out.getvalue(), verified)
                self.assertNotIn("Synthetic 731", out.getvalue())

    @unittest.skipUnless(os.name == "nt", "Windows file API")
    def test_typed_save_new_text_verifies_file_and_refuses_overwrite(self):
        from jarvis.__main__ import main
        from jarvis.windows_worker import WindowsWorker

        capability = "pc.save_new_text"
        text = "Sentetik \u00e7i\u00e7ek 731"
        self.assertNotIn(capability, {item.entry_id for item in WindowsWorker.catalog.cards()})
        with tempfile.TemporaryDirectory() as isolated:
            dest = Path(isolated) / "controlled.txt"
            with patch.dict(os.environ, {"LOCALAPPDATA": isolated}):
                for value, status in ((text, 0), ("replacement", 1)):
                    out = StringIO()
                    with redirect_stdout(out), patch("sys.stdin", StringIO(value + "\n")), \
                            patch("sys.argv", ["jarvis", "--control", capability, str(dest)]):
                        self.assertEqual(main(), status)
                    self.assertEqual(dest.read_bytes(), text.encode("utf-8"))
                    self.assertNotIn(value, out.getvalue())
            for record in Path(isolated).rglob("*"):
                if record.is_file() and record != dest:
                    self.assertNotIn(text.encode("utf-8"), record.read_bytes())

    @unittest.skipUnless(os.name == "nt", "Windows file API")
    def test_save_new_text_requires_live_admission_and_rejects_invalid_targets(self):
        from jarvis.windows_device import WindowsDevice

        device = WindowsDevice()
        with tempfile.TemporaryDirectory() as isolated:
            base = Path(isolated)
            dest = base / "not-created.txt"
            admitted = []
            def deny(target):
                admitted.append(target)
                return False
            try:
                device.save_new_text(str(dest), "text", admit=deny)
            except OSError:
                # Preserve the native failing frame if path setup failed before admission.
                if not admitted:
                    raise
            else:
                self.fail("denied file creation must fail")
            self.assertEqual(admitted, [str(dest)])
            self.assertFalse(dest.exists())
            for path in ("relative.txt", str(base / ".." / "escaped.txt"),
                         str(base / "CON.txt"), str(base / "a:stream.txt"),
                         str(base / "executable.exe"), str(base / "missing" / "leaf.txt")):
                with self.subTest(path=path), self.assertRaises((ValueError, OSError)):
                    device.save_new_text(path, "text", admit=deny)
            self.assertEqual(admitted, [str(dest)])
            self.assertEqual(list(base.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Windows file API")
    def test_typed_existing_text_checks_expected_bytes_without_disclosing_read_content(self):
        from jarvis.__main__ import main
        from jarvis.windows_worker import WindowsWorker

        action = "pc.verify_text_file"
        text = "Deneme \u0131\u015f\u0131k 582"
        self.assertNotIn(action, {item.entry_id for item in WindowsWorker.catalog.cards()})
        with tempfile.TemporaryDirectory() as isolated:
            root = Path(isolated)
            dest, other = root / "selected.txt", root / "other.txt"
            dest.write_bytes(text.encode("utf-8"))
            other.write_bytes(b"unrelated")
            for path, expected, status in ((dest, text, 0), (dest, "incorrect", 1),
                                           (other, text, 1), (root / "absent.txt", text, 1)):
                out = StringIO()
                with patch.dict(os.environ, {"LOCALAPPDATA": isolated}), redirect_stdout(out), \
                        patch("sys.stdin", StringIO(expected + "\n")), \
                        patch("sys.argv", ["jarvis", "--control", action, str(path)]):
                    try:
                        observed = main()
                    except SystemExit as error:
                        observed = error.code
                    self.assertEqual(observed, status)
                self.assertNotIn(text, out.getvalue())
                self.assertNotIn("unrelated", out.getvalue())
            self.assertEqual(dest.read_bytes(), text.encode("utf-8"))
            self.assertEqual(other.read_bytes(), b"unrelated")
            for record in root.rglob("*"):
                if record.is_file() and record not in (dest, other):
                    self.assertNotIn(text.encode("utf-8"), record.read_bytes())

    def test_typed_packaged_app_receipt_requires_verified_identity(self):
        from jarvis.__main__ import main
        from jarvis.windows_worker import WindowsWorker

        capability = "pc.verify_foreground_app"
        self.assertNotIn(capability, {entry.entry_id for entry in WindowsWorker.catalog.cards()})
        for verified in (True, False):
            with tempfile.TemporaryDirectory() as isolated, \
                    patch.dict(os.environ, {"LOCALAPPDATA": isolated}), redirect_stdout(StringIO()), \
                    patch("sys.argv", ["jarvis", "--control", capability, "notepad"]), \
                    patch("jarvis.__main__.WindowsDevice") as cls:
                device = cls.return_value
                if verified:
                    device.verify_packaged_foreground.return_value = True
                else:
                    device.verify_packaged_foreground.side_effect = OSError("mismatched application")
                self.assertEqual(main(), 0 if verified else 1)
                device.verify_packaged_foreground.assert_called_once_with("notepad")
                device.launch.assert_not_called()

    def test_typed_calculator_display_verifies_without_disclosing_label(self):
        from jarvis.__main__ import main
        from jarvis.windows_worker import WindowsWorker

        capability = "pc.verify_calculator_display"
        label = "Synthetic Calculator result forty-two"
        self.assertNotIn(capability, {entry.entry_id for entry in WindowsWorker.catalog.cards()})
        for match in (True, False):
            with tempfile.TemporaryDirectory() as isolated, \
                    patch.dict(os.environ, {"LOCALAPPDATA": isolated}), redirect_stdout(StringIO()) as out, \
                    patch("sys.stdin", StringIO(label + "\n")), \
                    patch("sys.argv", ["jarvis", "--control", capability, "foreground"]), \
                    patch("jarvis.__main__.WindowsDevice") as cls:
                device = cls.return_value
                if match:
                    device.verify_calculator_display.return_value = True
                else:
                    device.verify_calculator_display.side_effect = OSError("test mismatch")
                self.assertEqual(main(), 0 if match else 1)
                device.verify_calculator_display.assert_called_once_with(label)
                self.assertNotIn(label, out.getvalue())
                for path in Path(isolated).rglob("*"):
                    if path.is_file():
                        self.assertNotIn(label.encode(), path.read_bytes())

    def test_typed_calculator_digit_uses_one_guarded_effect_without_model_or_result_text(self):
        from contextlib import nullcontext
        from jarvis.__main__ import main
        from jarvis.windows_worker import WindowsWorker

        key = "pc.invoke_calculator_digit"
        binding = "1|1000.101." + "a" * 64
        label = "Synthetic result 1"
        self.assertNotIn(key, {card.entry_id for card in WindowsWorker.catalog.cards()})
        for verified in (True, False):
            with self.subTest(verified=verified), tempfile.TemporaryDirectory() as isolated:
                def native(value, expected, *, admit):
                    self.assertEqual((value, expected), (binding, label))
                    self.assertTrue(admit("calculator fixture"))
                    self.assertFalse(admit("calculator fixture"))
                    if not verified:
                        raise OSError("wrong observed display")
                    return "calculator fixture"

                out = StringIO()
                with patch.dict(os.environ, {"LOCALAPPDATA": isolated}), redirect_stdout(out), \
                        patch("sys.stdin", StringIO(label + "\n")), \
                        patch("sys.argv", ["jarvis", "--control", key, binding]), \
                        patch("jarvis.windows_worker.desktop_effect_reservation",
                              side_effect=lambda: nullcontext(True)), \
                        patch("jarvis.__main__.WindowsDevice") as device:
                    device.return_value.invoke_calculator_digit.side_effect = native
                    self.assertEqual(main(), 0 if verified else 1)
                    device.return_value.invoke_calculator_digit.assert_called_once()
                self.assertNotIn(label, out.getvalue())
                self.assertFalse(any(label.encode() in f.read_bytes() for f in Path(isolated).rglob("*")
                                     if f.is_file()))


    def test_typed_window_switch_obeys_verification_and_stays_out_of_brain(self):
        from contextlib import nullcontext
        from jarvis.__main__ import main
        from jarvis.windows_worker import WindowsWorker

        identify, activate = "pc.identify_switch_window", "pc.activate_window"
        token = "1000.101." + "a" * 64
        self.assertTrue({identify, activate}.isdisjoint(
            entry.entry_id for entry in WindowsWorker.catalog.cards()))
        for allowed in (True, False):
            with tempfile.TemporaryDirectory() as isolated, \
                    patch.dict(os.environ, {"LOCALAPPDATA": isolated}), redirect_stdout(StringIO()), \
                    patch("jarvis.windows_worker.desktop_effect_reservation",
                          side_effect=lambda: nullcontext(True)), \
                    patch("jarvis.__main__.WindowsDevice") as cls:
                device = cls.return_value
                device.packaged_switch_token.return_value = token
                with patch("sys.argv", ["jarvis", "--control", identify, "notepad"]):
                    self.assertEqual(main(), 0)
                device.packaged_switch_token.assert_called_once_with("notepad")

                def native(binding, *, admit):
                    self.assertEqual(binding, "notepad|" + token)
                    self.assertTrue(admit("observed-window"))
                    if not allowed:
                        raise OSError("Windows declined")
                    return "observed-window"

                device.activate_packaged_window.side_effect = native
                with patch("sys.argv", ["jarvis", "--control", activate, "notepad|" + token]):
                    self.assertEqual(main(), 0 if allowed else 1)
                device.activate_packaged_window.assert_called_once()

    def test_cancellation_during_desktop_admission_prevents_native_effect(self):
        from contextlib import nullcontext
        from jarvis.__main__ import main
        from jarvis.windows_worker import WindowsWorker

        key = "pc.invoke_calculator_digit"
        original = WindowsWorker._perform
        invokes = []

        def perform(worker, authorization, cancelled, correlation, admit=None):
            def cancel_while_admitting(target):
                accepted = admit(target)
                self.assertIs(accepted, True)
                cancelled.set()
                return accepted

            return original(worker, authorization, cancelled, correlation, cancel_while_admitting)

        def native(value, expected, *, admit):
            if not admit("synthetic button"):
                raise OSError("cancelled before native effect")
            invokes.append((value, expected))
            return "synthetic button"

        with tempfile.TemporaryDirectory() as isolated, \
                patch.dict(os.environ, {"LOCALAPPDATA": isolated}), redirect_stdout(StringIO()), \
                patch("sys.argv", ["jarvis", "--control", key, "1|1000.101." + "0" * 64]), \
                patch("sys.stdin", StringIO("Synthetic 1\n")), \
                patch("jarvis.windows_worker.desktop_effect_reservation",
                      side_effect=lambda: nullcontext(True)), \
                patch.object(WindowsWorker, "_perform", perform), \
                patch("jarvis.__main__.WindowsDevice") as fixture:
            fixture.return_value.invoke_calculator_digit.side_effect = native
            self.assertEqual(main(), 1)
        self.assertEqual(invokes, [])


    def test_typed_switch_distinguishes_windows_denial_from_uncertain_effect(self):
        from contextlib import nullcontext
        from jarvis import windows_device as desktop
        from jarvis.__main__ import main

        key = "pc.activate_window"
        token = "1000.101." + "a" * 64
        device = desktop.WindowsDevice()
        for stable, expected in ((True, "Windows pencereyi öne almadı"), (False, "etki belirsiz")):
            with self.subTest(stable=stable), tempfile.TemporaryDirectory() as isolated:
                # Only Windows' explicit False with unchanged source is known not to have switched.
                from test_desktop_observation import observation
                from dataclasses import replace
                frame = replace(observation(), application_model_id=desktop.PACKAGED_APPLICATIONS["notepad"])
                digest = device._switch_window_digest(1000, frame, frame.identity)
                token = "1000.101." + digest
                with patch.dict(os.environ, {"LOCALAPPDATA": isolated}), redirect_stdout(StringIO()) as out, \
                        patch("sys.argv", ["jarvis", "--control", key, "notepad|" + token]), \
                        patch("jarvis.windows_worker.desktop_effect_reservation",
                              side_effect=lambda: nullcontext(True)), \
                        patch("jarvis.__main__.WindowsDevice", return_value=device), \
                        patch.object(device, "_packaged_target", return_value=(frame, frame.identity)), \
                        patch.object(desktop, "time", return_value=1001), \
                        patch.object(desktop, "_foreground_handle", return_value=202,
                                     side_effect=([202] * 3 + ([202] * 4 if stable else [303]))), \
                        patch.object(desktop, "_activate_window_once", return_value=False) as native:
                    self.assertEqual(main(), 1)
                native.assert_called_once_with(101)
                self.assertIn(expected, out.getvalue())
                if stable:
                    self.assertNotIn("etki belirsiz", out.getvalue())


    def test_typed_window_effect_uses_one_admission_and_verified_receipt(self):
        from contextlib import nullcontext
        from jarvis.__main__ import main
        from jarvis.windows_worker import WindowsWorker

        token = "1000.101." + "a" * 64
        actions = ("pc.identify_foreground_window", "pc.minimize_window", "pc.restore_window")
        self.assertTrue(set(actions).isdisjoint({entry.entry_id for entry in WindowsWorker.catalog.cards()}))
        for key, value, expected_status, expected_minimized in (
                (actions[0], "notepad", 0, None),
                (actions[1], "notepad|" + token, 0, True),
                (actions[2], "notepad|" + token, 1, False)):
            with tempfile.TemporaryDirectory() as isolated, \
                    patch.dict(os.environ, {"LOCALAPPDATA": isolated}), redirect_stdout(StringIO()) as out, \
                    patch("sys.argv", ["jarvis", "--control", key, value]), \
                    patch("jarvis.windows_worker.desktop_effect_reservation",
                          side_effect=lambda: nullcontext(True)), \
                    patch("jarvis.__main__.WindowsDevice") as cls:
                device = cls.return_value
                device.packaged_window_token.return_value = token

                def place(binding, minimized, *, admit):
                    self.assertEqual(binding, value)
                    self.assertIs(minimized, expected_minimized)
                    self.assertTrue(admit("observed-fixture"))
                    self.assertFalse(admit("observed-fixture"))
                    if expected_status:
                        raise OSError("not observed")
                    return "observed-fixture"

                device.set_packaged_window_state.side_effect = place
                self.assertEqual(main(), expected_status)
                if key == actions[0]:
                    self.assertIn(token, out.getvalue())
                    device.set_packaged_window_state.assert_not_called()
                else:
                    device.set_packaged_window_state.assert_called_once()
                    self.assertEqual("g\u00f6zlenen=True" in out.getvalue(), expected_status == 0)

    @unittest.skipUnless(os.name == "nt", "Windows handle rename")
    def test_typed_text_rename_round_trips_same_file_without_overwrite(self):
        from jarvis.__main__ import main
        from jarvis.windows_worker import WindowsWorker

        action = "pc.rename_text_file"
        self.assertNotIn(action, {e.entry_id for e in WindowsWorker.catalog.cards()})
        with tempfile.TemporaryDirectory() as isolated:
            root = Path(isolated)
            old, new, taken = (root / name for name in ("before.txt", "after.txt", "taken.txt"))
            old.write_bytes(b"rename fixture")
            taken.write_bytes(b"untouched")
            original = old.stat()
            for source, destination, want_exit in ((old, taken, 1), (old, new, 0),
                                                    (new, old, 0), (old, root / "sub" / new.name, 1)):
                out = StringIO()
                with patch.dict(os.environ, {"LOCALAPPDATA": isolated}), redirect_stdout(out), \
                        patch("sys.argv", ["jarvis", "--control", action,
                                           str(source) + "|" + str(destination)]):
                    try:
                        code = main()
                    except SystemExit as error:
                        code = error.code
                self.assertEqual(code, want_exit)
                expected = destination if want_exit == 0 else source
                self.assertTrue(os.path.samestat(original, expected.stat()))
                self.assertEqual(expected.read_bytes(), b"rename fixture")
                self.assertEqual(taken.read_bytes(), b"untouched")
                if want_exit == 0:
                    self.assertFalse(source.exists())
                self.assertNotIn("rename fixture", out.getvalue())

    @unittest.skipUnless(os.name == "nt", "Windows handle rename")
    def test_text_rename_denies_late_destination_and_cannot_rename_unadmitted_source(self):
        from jarvis.windows_device import WindowsDevice

        with tempfile.TemporaryDirectory() as isolated:
            root = Path(isolated)
            source, destination = root / "original.txt", root / "target.txt"
            source.write_bytes(b"original fixture")
            original = source.stat()
            binding = str(source) + "|" + str(destination)
            worker = WindowsDevice()
            with self.assertRaises(OSError):
                worker.rename_text_file(binding, admit=lambda _: False)
            self.assertFalse(destination.exists())
            self.assertTrue(os.path.samestat(source.stat(), original))

            def admit(_):
                destination.write_bytes(b"created during admission")
                return True

            with self.assertRaises(OSError):
                worker.rename_text_file(binding, admit=admit)
            self.assertEqual(destination.read_bytes(), b"created during admission")
            self.assertEqual(source.read_bytes(), b"original fixture")
            self.assertTrue(os.path.samestat(source.stat(), original))

    def test_foreground_control_summary_uses_local_receipt(self):
        from jarvis.decision import ActionProposal, Argument, GoalRelation, TaskShape
        from jarvis.windows_device import ControlObservation, ControlTree, Window, WindowObservation

        window = Window(Path("C:/Synthetic/Fixture.exe"), 51, 100, 12345, 52)
        observed = WindowObservation(window, "Fixture", "PRIVATE_WINDOW_TITLE")
        root = ControlObservation((1,), "", "", "ControlType.Window", True, False, False, ())
        button = ControlObservation((2,), "PRIVATE_ID", "PRIVATE_LABEL", "ControlType.Button",
                                    True, False, False, ("invoke",))
        for unchanged, complete, permitted in ((True, True, True), (False, True, True),
                                               (True, False, True), (True, True, False)):
            with self.subTest(unchanged=unchanged, complete=complete, permitted=permitted):
                async def answer(hub, profile, context, catalog, *, route, **kwargs):
                    action = ActionProposal("pc.read_foreground_controls",
                                            (Argument("scope", "foreground" if permitted else "elsewhere"),))
                    decision = BrainDecision(context.request, DecisionKind.TASK, "pc",
                                             relation=GoalRelation.NEW, task_shape=TaskShape.DIRECT,
                                             action=action, reply="PRIVATE_MODEL_ANSWER")
                    return BrainTurn(decision, 5, route.provider_id, route.model_id)

                stdout = StringIO()
                route = ModelRoute("fake", "model", ModelAccess.FREE_REMOTE)
                handles = iter((100, 100, 100 if unchanged else 200))
                with patch("sys.stdin", StringIO("On plandaki pencerenin kontrollerini say.\n")), \
                        redirect_stdout(stdout), patch("jarvis.__main__.brain_decide", new=answer), \
                        patch("jarvis.windows_device._foreground_handle", side_effect=lambda: next(handles)), \
                        patch("jarvis.windows_device._inspect_window", return_value=observed) as inspect, \
                        patch("jarvis.windows_device._observe_controls",
                              return_value=ControlTree(window, (root, button), complete)) as read:
                    self.assertEqual(text_session(ProfilePaths(self.root), 0, hub=None, route=route), 0)
                out = stdout.getvalue()
                self.assertEqual("pc.read_foreground_controls; g\u00f6zlenen=1" in out,
                                 unchanged and complete and permitted, out)
                self.assertNotIn("PRIVATE_", out)
                if permitted:
                    read.assert_called_once_with(window)
                    self.assertTrue(all(call.kwargs == {"details": False} for call in inspect.call_args_list))
                else:
                    read.assert_not_called()
                    inspect.assert_not_called()


    def test_natural_read_uses_worker_receipt_instead_of_model_claim(self):
        from jarvis.decision import ActionProposal, Argument, GoalRelation, TaskShape

        async def answer(hub, profile, context, catalog, *, route, allow_alternative, allow_remote_recall, lookup_record, load_recall, on_event):
            decision = BrainDecision(context.request, DecisionKind.TASK, "clock",
                                     relation=GoalRelation.NEW, task_shape=TaskShape.DIRECT,
                                     action=ActionProposal("clock.read", (Argument("zone", "local"),)),
                                     reply="Sahte model sonucu 99:99")
            return BrainTurn(decision, 5, route.provider_id, route.model_id)

        stdout = StringIO()
        route = ModelRoute("fake", "model", ModelAccess.FREE_REMOTE)
        with patch("sys.stdin", StringIO("Şu anda yerel saat nedir?\n")), redirect_stdout(stdout), \
                patch("jarvis.__main__.brain_decide", new=answer):
            self.assertEqual(text_session(ProfilePaths(self.root), 0, hub=None, route=route), 0)
        self.assertRegex(stdout.getvalue(), r"clock.read; gözlenen=\d\d:\d\d:\d\d")
        self.assertNotIn("99:99", stdout.getvalue())
        events = self.records()
        self.assertFalse(any(e["event"] == "reflex.matched" for e in events))
        self.assertEqual([e["status"] for e in events if e["event"] == "worker.result"], ["ok"])
        memory = Memory(ProfilePaths(self.root))
        turn, = memory.history(memory.conversations()[0])
        self.assertRegex(turn.reply, r"clock.read; gözlenen=\d\d:\d\d:\d\d")

    def test_voice_final_uses_same_brain_core_and_clock_receipt_without_write_authority(self):
        from jarvis.decision import ActionProposal, Argument, GoalRelation, TaskShape
        from jarvis.request import RequestSource
        from jarvis.voice_input import CaptureGate
        from jarvis.windows_device import WindowsDevice

        received = []

        def microphone(origin, model_dir, device, *, output):
            for text in ("Şu an saat kaç?", "Ekranı yüzde 48 yap."):
                gate = CaptureGate()
                handle = gate.begin(origin.profile_id, origin.session_id)
                gate.release(handle)
                yield gate.final(handle, text)

        async def answer(hub, profile, context, catalog, *, route, allow_alternative, allow_remote_recall, lookup_record, load_recall, on_event):
            received.append(context.request.source)
            action = (ActionProposal("clock.read", (Argument("zone", "local"),))
                      if len(received) == 1 else
                      ActionProposal("pc.set_brightness", (Argument("level", 48),)))
            decision = BrainDecision(context.request, DecisionKind.TASK, "test",
                                     relation=GoalRelation.NEW, task_shape=TaskShape.DIRECT,
                                     action=action, reply="Model sonucu.")
            return BrainTurn(decision, 5, route.provider_id, route.model_id)

        stdout = StringIO()
        route = ModelRoute("gemini", "gemini-3.5-flash-lite", ModelAccess.FREE_REMOTE)
        with redirect_stdout(stdout), patch("jarvis.__main__.microphone_finals", new=microphone), \
                patch("jarvis.__main__.brain_decide", new=answer), \
                patch("jarvis.__main__.VoiceOutput.open") as open_voice, \
                patch.object(WindowsDevice, "write_level") as write:
            self.assertEqual(text_session(ProfilePaths(self.root), 0, hub=None, route=route,
                                          voice_model_dir=self.root, speech_model_dir=self.root), 0)
        write.assert_not_called()
        self.assertEqual(received, [RequestSource.VOICE, RequestSource.VOICE])
        self.assertRegex(stdout.getvalue(), r"clock.read; gözlenen=\d\d:\d\d:\d\d")
        self.assertIn("Yürütülmedi:", stdout.getvalue())
        self.assertEqual([e["source"] for e in self.records() if e["event"] == "worker.result"],
                         ["voice"])
        memory = Memory(ProfilePaths(self.root))
        turns = memory.history(memory.conversations()[0])
        self.assertEqual([turn.request.source for turn in turns], received)
        self.assertRegex(turns[0].reply, r"clock.read; gözlenen=\d\d:\d\d:\d\d")
        output = open_voice.return_value
        observed = turns[0].reply.rsplit("gözlenen=", 1)[1]
        from jarvis.core_goals import GoalCore
        from jarvis.request import RequestOrigin
        from jarvis.runtime import GoalLifecycle

        request = turns[0].request
        origin = RequestOrigin(request.session_id, request.owner_id, request.profile_id, request.source)
        goals = GoalCore(ProfilePaths(self.root))
        conv = memory.conversations()[0]
        cards = goals.cards(conv, request, origin=origin)
        self.assertEqual(len(cards), 1)
        accepted = goals.read(cards[0].identity.goal_id, conv, request, origin=origin)
        self.assertEqual(accepted.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual(accepted.result_value, observed)
        attempt, = goals.execution_records(accepted.identity.goal_id, conv, request, origin=origin)
        self.assertEqual(attempt.request_id, request.request_id)
        self.assertEqual(accepted.result_reference.reference_id, attempt.attempt_id)
        self.assertEqual({ref.kind for ref in accepted.evidence}, {"core_receipt", "windows_observation"})
        hour, minute, _ = observed.split(":")
        self.assertEqual([call.args[0] for call in output.speak.call_args_list],
                         [f"Saat {int(hour)} {minute}.", turns[1].reply])
        output.stop.assert_called_once_with()

    def test_released_voice_reads_foreground_but_cannot_open_browser(self):
        from unittest.mock import Mock
        from jarvis.decision import ActionProposal, Argument, GoalRelation, TaskShape
        from jarvis.request import RequestSource
        from jarvis.voice_input import CaptureGate
        from jarvis.windows_device import WindowsDevice

        def incoming(origin, model_dir, device, *, output):
            for text in ("Ön plandaki pencerenin kontrollerini say.", "Chrome aç."):
                gate = CaptureGate()
                handle = gate.begin(origin.profile_id, origin.session_id)
                gate.release(handle)
                yield gate.final(handle, text)

        actions = iter((ActionProposal("pc.read_foreground_controls", (Argument("scope", "foreground"),)),
                        ActionProposal("pc.open_app", (Argument("app", "chrome"),))))

        async def answer(hub, profile, context, catalog, *, route, **kwargs):
            self.assertEqual(context.request.source, RequestSource.VOICE)
            decision = BrainDecision(context.request, DecisionKind.TASK, "test",
                                     relation=GoalRelation.NEW, task_shape=TaskShape.DIRECT, action=next(actions))
            return BrainTurn(decision, 5, route.provider_id, route.model_id)

        stdout = StringIO()
        route = ModelRoute("fixture", "model", ModelAccess.FREE_REMOTE)
        tree = Mock(complete=True, controls=[object(), Mock(offscreen=False, password=False)])
        with redirect_stdout(stdout), patch("jarvis.__main__.microphone_finals", new=incoming), \
                patch("jarvis.__main__.brain_decide", new=answer), \
                patch.object(WindowsDevice, "observe_foreground_controls", return_value=tree) as observe, \
                patch.object(WindowsDevice, "launch") as launch:
            self.assertEqual(text_session(ProfilePaths(self.root), 0, hub=None, route=route,
                                          voice_model_dir=self.root), 0)
        observe.assert_called_once()
        launch.assert_not_called()
        self.assertIn("pc.read_foreground_controls; gözlenen=1", stdout.getvalue())
        self.assertIn("Bu işlem için yazılı giriş kullan.", stdout.getvalue())

    def test_released_and_raw_voice_cannot_write_windows_state(self):
        from uuid import uuid4
        from jarvis.decision import ActionProposal, Argument, GoalRelation, LocalEffect, TaskShape
        from jarvis.voice_input import CaptureGate
        from jarvis.windows_device import WindowsDevice

        received = []

        def incoming(origin, model_dir, device, *, output):
            text = "Ekranı yüzde 48 yap."
            yield origin.create(uuid4().hex, datetime.now(timezone.utc), text=text)
            gate = CaptureGate()
            handle = gate.begin(origin.profile_id, origin.session_id)
            gate.release(handle)
            yield gate.final(handle, text)

        async def answer(hub, profile, context, catalog, *, route, allow_alternative, allow_remote_recall, lookup_record, load_recall, on_event):
            received.append(context.request.request_id)
            result = BrainDecision(
                context.request, DecisionKind.TASK, "tek ayar", relation=GoalRelation.NEW,
                task_shape=TaskShape.DIRECT, domain_id="pc",
                action=ActionProposal("pc.set_brightness", (Argument("level", 48),)),
                local_effect=LocalEffect("screen", "set", 48),
            )
            return BrainTurn(result, 5, route.provider_id, route.model_id)

        stdout = StringIO()
        route = ModelRoute("gemini", "gemini-3.5-flash-lite", ModelAccess.FREE_REMOTE)
        with redirect_stdout(stdout), patch("jarvis.__main__.microphone_finals", new=incoming), \
                patch("jarvis.__main__.brain_decide", new=answer), \
                patch("jarvis.__main__.VoiceOutput.open") as speech, \
                patch.object(WindowsDevice, "read_level") as read, \
                patch.object(WindowsDevice, "write_level") as write:
            self.assertEqual(text_session(ProfilePaths(self.root), 0, hub=None, route=route,
                                          voice_model_dir=self.root, speech_model_dir=self.root), 0)
        speaker = speech.return_value
        self.assertTrue(speaker.speak.call_args_list[0].args[0].startswith("Yürütülmedi:"))
        self.assertTrue(speaker.speak.call_args_list[1].args[0].startswith("Yürütülmedi:"))
        self.assertEqual(len(received), 2)
        read.assert_not_called()
        write.assert_not_called()
        self.assertEqual(sum(line.startswith("JARVIS: Yürütülmedi:") for line in stdout.getvalue().splitlines()), 2)
        self.assertFalse([e for e in self.records() if e["event"] == "worker.result"])

    def test_desktop_without_stdin_separates_status_and_uses_the_single_mute_owner(self):
        from uuid import uuid4
        from unittest.mock import Mock

        desktop = Mock()
        def configure(text_origin, *_):
            desktop.requests.return_value = iter(
                text_origin.create(uuid4().hex, datetime.now(timezone.utc), text=text)
                for text in ("Merhaba", "sus")
            )
        desktop.configure.side_effect = configure
        with patch("sys.stdin", None), redirect_stdout(StringIO()), \
                patch("jarvis.__main__.VoiceOutput.open") as audio:
            self.assertEqual(text_session(ProfilePaths(self.root), 0, hub=None,
                                          desktop=desktop, speech_model_dir=self.root), 0)
        desktop.set_muted.assert_called_once_with(True)
        self.assertIs(desktop.configure.call_args.args[2], audio.return_value)
        memory = Memory(ProfilePaths(self.root))
        conversation_id, = memory.conversations()
        greeting, mute = memory.history(conversation_id)
        self.assertIsNone(greeting.reply)
        self.assertIn("henüz işlenemiyor", desktop.request_status.call_args.args[0])
        self.assertEqual(mute.reply, "JARVIS sesi kapatıldı.")
        desktop.reply.assert_called_once_with(mute.reply, None)
        self.assertFalse([e for e in self.records() if e["event"] == "worker.result"])

    def test_written_model_report_cannot_execute_or_store_a_success_claim(self):
        from jarvis.decision import ActionProposal, Argument, GoalRelation, TaskShape
        from jarvis.windows_device import WindowsDevice

        async def answer(hub, profile, context, catalog, *, route, allow_alternative, allow_remote_recall, lookup_record, load_recall, on_event):
            decision = BrainDecision(context.request, DecisionKind.TASK, "device",
                                     relation=GoalRelation.NEW, task_shape=TaskShape.DIRECT,
                                     action=ActionProposal("pc.set_brightness", (Argument("level", 48),)),
                                     reply="Ekranı 48 yaptım.")
            return BrainTurn(decision, 5, route.provider_id, route.model_id)

        stdout = StringIO()
        route = ModelRoute("fake", "model", ModelAccess.FREE_REMOTE)
        text = "Kardeşim ekranı yüzde 48 yap demiş galiba.\n"
        with patch("sys.stdin", StringIO(text)), redirect_stdout(stdout), \
                patch("jarvis.__main__.brain_decide", new=answer), \
                patch.object(WindowsDevice, "read_level") as read, \
                patch.object(WindowsDevice, "write_level") as write:
            self.assertEqual(text_session(ProfilePaths(self.root), 0, hub=None, route=route), 0)
        read.assert_not_called()
        write.assert_not_called()
        self.assertNotIn("Ekranı 48 yaptım.", stdout.getvalue())
        self.assertFalse(any(e["event"] == "worker.result" for e in self.records()))
        memory = Memory(ProfilePaths(self.root))
        turn, = memory.history(memory.conversations()[0])
        self.assertIn("Yürütülmedi:", turn.reply)
        self.assertNotIn("Ekranı 48 yaptım.", turn.reply)

    def test_natural_reads_keep_working_when_a_reference_is_pending(self):
        from jarvis.decision import ActionProposal, Argument, GoalRelation, TaskShape

        def clock(request):
            return BrainDecision(request, DecisionKind.TASK, "clock", GoalRelation.NEW,
                                 task_shape=TaskShape.DIRECT,
                                 action=ActionProposal("clock.read", (Argument("zone", "local"),)))

        def date(request):
            return BrainDecision(request, DecisionKind.TASK, "date", GoalRelation.NEW,
                                 task_shape=TaskShape.DIRECT,
                                 action=ActionProposal("date.read", (Argument("zone", "local"),)))

        outputs = iter((
            lambda request: BrainDecision(request, DecisionKind.CHAT, "chat", reply="Merhaba."),
            lambda request: BrainDecision(request, DecisionKind.TASK, "summary",
                                          missing_fields=("reference",)),
            clock,
            date,
        ))

        async def answer(hub, profile, context, catalog, *, route, allow_alternative, allow_remote_recall, lookup_record, load_recall, on_event):
            return BrainTurn(next(outputs)(context.request), 5, route.provider_id, route.model_id)

        stdout = StringIO()
        route = ModelRoute("fake", "model", ModelAccess.FREE_REMOTE)
        text = ("Selam.\nBunu özetler misin?\n"
                "Şu an yerel saat nedir?\nBugünün tam tarihini söyler misin?\n")
        with patch("sys.stdin", StringIO(text)), redirect_stdout(stdout), \
                patch("jarvis.__main__.brain_decide", new=answer):
            self.assertEqual(text_session(ProfilePaths(self.root), 0, hub=None, route=route), 0)

        result = stdout.getvalue()
        self.assertEqual(result.count("Hangi önceki yanıtı kastediyorsun?"), 1)
        self.assertRegex(result, r"clock.read; gözlenen=\d\d:\d\d:\d\d")
        self.assertRegex(result, r"date.read; gözlenen=\d{4}-\d\d-\d\d")
        memory = Memory(ProfilePaths(self.root))
        conversation, = memory.conversations()
        turns = memory.history(conversation)
        self.assertEqual(memory.open_question(conversation).request_id, turns[1].request.request_id)
        observed = [e["request_id"] for e in self.records()
                    if e["event"] == "worker.result" and e["status"] == "ok"]
        self.assertEqual(observed, [turn.request.request_id for turn in turns[2:]])

    def test_exact_reflex_leaves_pending_reference_unanswered(self):
        self.assertEqual(self.run_app("önceki istek\n").returncode, 0)
        memory = Memory(ProfilePaths(self.root))
        conversation, = memory.conversations()
        turn, = memory.history(conversation)
        pending = memory.ask(conversation, turn.request.request_id, reference_kind="last_output",
                             asked_at=datetime.now(timezone.utc))
        result = subprocess.run([*self.command, "--resume-conversation", conversation],
                                input="sus\n", capture_output=True, text=True,
                                encoding="utf-8", timeout=20, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("reflex.matched", [event["event"] for event in self.records()])
        self.assertEqual(memory.open_question(conversation), pending)

    def test_history_survives_real_process_restart_with_explicit_conversation(self):
        first = self.run_app("önceki özel mesaj\n")
        self.assertEqual(first.returncode, 0, first.stderr)
        memory = Memory(ProfilePaths(self.root))
        conversation, = memory.conversations()
        self.assertIn(conversation, first.stdout)
        listed = subprocess.run([*self.command, "--list-conversations"], capture_output=True,
                                text=True, encoding="utf-8", timeout=20, env=self.env)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(listed.stdout.strip(), conversation)
        resumed = subprocess.run([*self.command, "--resume-conversation", conversation],
                                 input="sonraki mesaj\n", capture_output=True, text=True,
                                 encoding="utf-8", timeout=20, env=self.env)
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        turns = memory.history(conversation)
        self.assertEqual([turn.request.text for turn in turns], ["önceki özel mesaj", "sonraki mesaj"])
        self.assertEqual(len({turn.request.session_id for turn in turns}), 2)
        self.assertTrue(all(turn.reply is None for turn in turns))
        self.assertNotIn("önceki özel mesaj", resumed.stdout + json.dumps(self.records(), ensure_ascii=False))
        self.assertEqual(self.run_app("ayrı konu\n").returncode, 0)
        self.assertEqual(len(memory.conversations()), 2)
        self.assertEqual(len(memory.history(conversation)), 2)

    def test_observed_history_requires_explicit_selection_no_model_call(self):
        secret = "önceki özel yanıt"
        first = self.run_app(secret + "\n")
        self.assertEqual(first.returncode, 0, first.stderr)
        memory = Memory(ProfilePaths(self.root))
        conversation, = memory.conversations()
        # Real absence of a model: the adapter observes only what it truly has. A turn
        # without an answer is not an observable source, so the honest state is "none".
        session = subprocess.run([*self.command, "--resume-conversation", conversation],
                                 input="bunu açıkla\n", capture_output=True, text=True,
                                 encoding="utf-8", timeout=20, env=self.env)
        self.assertEqual(session.returncode, 0, session.stderr)
        self.assertNotIn(secret, session.stdout + session.stderr)
        events = [event["event"] for event in self.records()]
        self.assertIn("credential_missing", session.stdout)
        self.assertIn("model.blocked", events)
        self.assertNotIn("model.attempt", events)
        turns = memory.history(conversation)
        self.assertEqual([turn.request.text for turn in turns], [secret, "bunu açıkla"])
        self.assertTrue(all(turn.reply is None for turn in turns))

    def test_explicit_memory_management_is_local_and_persistent(self):
        def command(*args, text=""):
            return subprocess.run([*self.command, *args], input=text, capture_output=True,
                                  text=True, encoding="utf-8", timeout=20, env=self.env)

        self.assertEqual(command("--set-preference", "response_length", text="özel kısa\n").returncode, 0)
        result = command("--list-preferences")
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = json.loads(result.stdout)
        self.assertEqual((entry["key"], entry["value"], entry["version"]),
                         ("response_length", "özel kısa", 1))
        result = command("--set-preference", "response_length", text="ayrıntılı\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("ayrıntılı", result.stdout + result.stderr)
        self.assertEqual(json.loads(command("--list-preferences").stdout)["version"], 2)
        blocked = command("--delete-preference", "response_length", "--task-class", "brain")
        self.assertEqual(blocked.returncode, 2)
        self.assertEqual(json.loads(command("--list-preferences").stdout)["value"], "ayrıntılı")
        self.assertEqual(command("--delete-preference", "response_length").returncode, 0)
        self.assertEqual(command("--list-preferences").stdout, "")
        self.assertEqual(command("--delete-preference", "response_length").returncode, 1)
        self.assertFalse((self.root / "logs").exists())

        self.assertEqual(self.run_app("sentetik geçmiş\n").returncode, 0)
        memory = Memory(ProfilePaths(self.root))
        conversation, = memory.conversations()
        before = self.records()
        shown = command("--show-conversation", conversation)
        self.assertEqual(shown.returncode, 0, shown.stderr)
        item = json.loads(shown.stdout)
        self.assertEqual(item["text"], "sentetik geçmiş")
        self.assertIsNone(item["reply"])
        self.assertEqual(self.records(), before)
        self.assertEqual(command("--show-conversation", "0" * 32).returncode, 1)

    def test_remote_selection_missing_key_is_local_error_without_local_engine(self):
        result = subprocess.run(
            [*self.command, "--provider", "groq", "--model", "openai/gpt-oss-20b"],
            input="Türkçe deneme\n", capture_output=True, text=True, encoding="utf-8",
            timeout=20, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("credential_missing", result.stdout)
        self.assertNotIn("Türkçe deneme", result.stdout + result.stderr)
        events = self.records()
        self.assertEqual([e["event"] for e in events],
                         ["application.started", "request.received", "model.blocked", "model.failed", "application.stopped"])
        self.assertEqual(events[2]["model"]["provider_id"], "groq")
        self.assertEqual(events[2]["error_code"], "credential_missing")
        self.assertNotIn("attempt_id", events[2])
        memory = Memory(ProfilePaths(self.root))
        turn, = memory.history(memory.conversations()[0])
        self.assertEqual(turn.request.text, "Türkçe deneme")
        self.assertIsNone(turn.reply)

    def test_task_class_cli_uses_catalog_and_rejects_unsupported(self):
        for task_class in ("vision", "embedding"):
            result = subprocess.run([*self.command, "--task-class", task_class],
                                    capture_output=True, text=True, encoding="utf-8",
                                    timeout=20, env=self.env)
            self.assertEqual(result.returncode, 2)
            self.assertIn("Görev sınıfı için uygun model yok", result.stderr)
        result = subprocess.run([*self.command, "--task-class", "brain"],
                                input="Merhaba\n", capture_output=True, text=True,
                                encoding="utf-8", timeout=20, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("gemini/gemini-3.5-flash-lite", result.stdout)
        self.assertIn("credential_missing", result.stdout)

    def test_alternative_rejects_local_primary(self):
        for args in (["--local-only", "--allow-free-alternative"],
                     ["--provider", "llama.cpp", "--model", "qwen2.5-coder:7b",
                      "--allow-free-alternative"]):
            result = subprocess.run([*self.command, *args], capture_output=True,
                                    text=True, encoding="utf-8", timeout=20, env=self.env)
            self.assertEqual(result.returncode, 2)
            self.assertFalse(self.root.exists())

    def test_gemini_accepts_approved_cloudflare_alternative(self):
        result = subprocess.run([*self.command, "--provider", "gemini", "--model",
                                 "gemini-3.5-flash-lite", "--task-class", "brain",
                                 "--allow-free-alternative"], input="",
                                capture_output=True, text=True, encoding="utf-8",
                                timeout=20, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("cloudflare/@cf/openai/gpt-oss-20b", result.stdout)

    def test_profile_lock_rejects_second_process_and_releases_on_termination(self):
        first = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, encoding="utf-8", env=self.env)
        try:
            ready = queue.Queue()
            reader = threading.Thread(target=lambda: ready.put(first.stdout.readline()), daemon=True)
            reader.start()
            self.assertIn("Yazılı giriş açık", ready.get(timeout=20))
            second = self.run_app()
            self.assertEqual(second.returncode, 2, second.stderr)
            self.assertIn("zaten açık", second.stderr)
            self.assertEqual(len(self.records()), 1)
            first.kill()
            first.wait(timeout=20)
            result = self.run_app()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual([e["event"] for e in self.records()],
                             ["application.started", "application.started", "application.stopped"])
        finally:
            if first.poll() is None:
                first.kill()
            first.communicate(timeout=20)

    def test_invalid_profile_fails_without_creating_profile(self):
        env = dict(self.env, LOCALAPPDATA="")
        result = self.run_app(env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("profil yolu geçersiz", result.stderr)
        self.assertFalse(self.root.exists())

    def test_log_failure_does_not_claim_startup(self):
        self.root.mkdir(parents=True)
        (self.root / "logs").write_text("not a directory", encoding="utf-8")
        result = self.run_app()
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Yazılı giriş açık", result.stdout)
        self.assertIn("erişimi başarısız", result.stderr)


@unittest.skipIf(sys.platform == "win32", "Non-Windows rejection")
class UnsupportedPlatformTests(unittest.TestCase):
    def test_non_windows_fails_explicitly(self):
        result = subprocess.run([sys.executable, "-m", "jarvis"], capture_output=True,
                                text=True, encoding="utf-8", timeout=20,
                                env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("Windows gerektiriyor", result.stderr)
