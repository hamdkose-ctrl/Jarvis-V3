"""06.2 — real authorization and Worker, simulated Windows I/O only."""

import asyncio
from threading import Event
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from jarvis.core import TrustedLocalControl, TrustedScope
from jarvis.decision import ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation, TaskShape
from jarvis.permission import apply
from jarvis.request import RequestOrigin, RequestSource
from jarvis.worker import Mismatch, NotAuthorized, Receipt, describe, execute
from jarvis.windows_device import Level, Window, WindowsDevice
from jarvis.windows_worker import WindowsWorker


class WindowsWorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.origin = RequestOrigin(uuid4().hex, "local", "test", RequestSource.TEXT)
        self.scope = TrustedScope("test", self.origin.session_id)
        self.enterContext(patch("jarvis.windows_device._program_files",
                                return_value=(Path("C:/Program Files"),)))
        self.device = Mock(spec=WindowsDevice)
        self.worker = WindowsWorker(self.device)

    async def run_action(self, capability, name, value, scope=None):
        request = self.origin.create(uuid4().hex, datetime.now(timezone.utc),
                                     text=f"Seviye %{value} yap" if name == "level" else "istek")
        decision = BrainDecision(request, DecisionKind.TASK, "test", GoalRelation.NEW,
                                 task_shape=TaskShape.DIRECT,
                                 action=ActionProposal(capability, (Argument(name, value),)))
        scope = scope or self.scope
        verdict = apply(decision, self.worker.catalog, scope,
                        trusted_control=TrustedLocalControl(request, decision.action))
        return await execute(verdict, self.worker.registry, scope)

    async def test_scope_and_invalid_targets_never_reach_device(self):
        for cap, name, value in (("pc.set_volume", "level", True),
                                 ("pc.set_brightness", "level", 101),
                                 ("pc.set_volume", "level", -1),
                                 ("clock.read", "zone", "UTC"),
                                 ("pc.open_app", "app", "cmd.exe"),
                                 ("pc.close_app", "app", "../chrome")):
            self.assertNotIsInstance(await self.run_action(cap, name, value), Receipt)
        for scope in (TrustedScope("other", self.scope.session_id), TrustedScope("test", uuid4().hex)):
            result = await self.run_action("pc.set_volume", "level", 47, scope)
            self.assertIsInstance(result, NotAuthorized)
        self.assertFalse(self.device.mock_calls)

    async def test_levels_require_exact_typed_readback_on_same_device(self):
        for cap in ("pc.set_volume", "pc.set_brightness"):
            for after in (None, Level("", 0), Level("B", 0), Level("A", None),
                          Level("A", False), Level("A", 0.0), Level("A", 1), Level("A", 0)):
                self.device.read_level.side_effect = [Level("A", 55), after]
                result = await self.run_action(cap, "level", 0)
                if after is not None and after.target == "A" and type(after.value) is int and after.value == 0:
                    self.assertIsInstance(result, Receipt)
                    self.assertEqual(result.observed, 0)
                else:
                    self.assertIsInstance(result, Mismatch, after)
            self.assertEqual(self.device.write_level.call_args.args, (cap, "A", 0))

    async def test_no_device_or_ambiguous_target_and_uncertain_write(self):
        for before in (None, Level("", 55), Level("A", True), OSError("private")):
            self.device.read_level.side_effect = [before]
            result = await self.run_action("pc.set_brightness", "level", 30)
            self.assertIsInstance(result, Mismatch)
            self.assertNotIn("private", describe(result))
        self.device.write_level.assert_not_called()
        self.device.read_level.side_effect = [Level("A", 55)]
        self.device.write_level.side_effect = TimeoutError("private")
        result = await self.run_action("pc.set_volume", "level", 30)
        self.assertIn("belirsiz", describe(result))
        self.assertNotIn("private", describe(result))
        self.assertEqual(self.device.write_level.call_count, 1)

    async def test_application_matches_path_and_observed_window_state(self):
        path = Path("C:/Program Files/Google/Chrome/Application/chrome.exe")
        self.device.application.return_value = path
        chrome = Window(path, 42, 101)
        other = Window(Path("C:/Elsewhere/chrome.exe"), 42, 101)
        self.device.windows.side_effect = [(), (chrome,), (chrome,), ()]
        opened = await self.run_action("pc.open_app", "app", "chrome")
        self.assertIsInstance(opened, Receipt)
        self.assertIs(opened.observed, True)
        self.device.launch.assert_called_once_with(path)
        closed = await self.run_action("pc.close_app", "app", "chrome")
        self.assertIsInstance(closed, Receipt)
        self.assertIs(closed.observed, False)
        self.device.close.assert_called_once_with(chrome)
        for before in ((chrome, chrome), (other,), None, ()):
            self.device.windows.side_effect = [before]
            result = await self.run_action("pc.close_app", "app", "chrome")
            self.assertIsInstance(result, Mismatch)
        self.assertEqual(self.device.close.call_count, 1)
        for after in ((other,), None):
            self.device.windows.side_effect = [(), after]
            self.assertIsInstance(await self.run_action("pc.open_app", "app", "chrome"), Mismatch)

    async def test_cancel_during_device_probe_prevents_write(self):
        started, release = Event(), Event()

        def read(capability):
            started.set()
            if not release.wait(3):
                raise TimeoutError()
            return Level("A", 33)

        self.device.read_level.side_effect = read
        task = asyncio.create_task(self.run_action("pc.set_volume", "level", 50))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        finally:
            release.set()
        await asyncio.get_running_loop().shutdown_default_executor()
        self.device.write_level.assert_not_called()

    async def test_matching_level_is_rechecked_without_a_write(self):
        self.device.read_level.side_effect = [Level("A", 39), Level("B", 39)]
        result = await self.run_action("pc.set_brightness", "level", 39)
        self.assertIsInstance(result, Mismatch)
        self.device.write_level.assert_not_called()

    async def test_changed_window_is_rejected_before_native_close(self):
        path = Path("C:/Program Files/Google/Chrome/Application/chrome.exe")
        old = Window(path, 123, 100)
        new = Window(path, 456, 100)
        with patch.object(WindowsDevice, "windows", return_value=(old,)), \
                patch("jarvis.windows_device._window", return_value=new), \
                patch("jarvis.windows_device.ct.windll", create=True) as native:
            with self.assertRaises(OSError):
                WindowsDevice().close(old)
            native.user32.PostMessageW.assert_not_called()

    async def test_wrong_installation_cannot_become_the_requested_app(self):
        wrong = Path("C:/Program Files/Microsoft/Edge/Application/msedge.exe")
        self.device.application.return_value = wrong
        self.device.windows.return_value = (Window(wrong, 42, 101),)
        self.assertIsInstance(await self.run_action("pc.open_app", "app", "chrome"), Mismatch)
        self.device.launch.assert_not_called()
        self.device.close.assert_not_called()

    async def test_device_read_error_before_change_is_not_an_unknown_write(self):
        self.device.read_level.side_effect = OSError("private")
        result = await self.run_action("pc.set_volume", "level", 12)
        self.assertIsInstance(result, Mismatch)
        self.assertIn("uygulanmadı", describe(result))
        self.device.write_level.assert_not_called()

    async def test_missing_application_or_still_visible_cannot_succeed(self):
        self.device.application.return_value = None
        self.assertIsInstance(await self.run_action("pc.open_app", "app", "edge"), Mismatch)
        self.device.launch.assert_not_called()
        path = Path("C:/Program Files/Microsoft/Edge/Application/msedge.exe")
        self.device.application.return_value = path
        self.device.windows.return_value = (Window(path, 32, 55),)
        with patch("jarvis.windows_worker.WINDOW_WAIT", 0):
            self.assertIsInstance(await self.run_action("pc.close_app", "app", "edge"), Mismatch)
        self.assertEqual(self.device.close.call_count, 1)
