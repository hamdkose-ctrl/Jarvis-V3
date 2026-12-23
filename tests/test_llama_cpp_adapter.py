"""10.4 local engine admission and process lifetime."""
import asyncio
import http.client
import os
import json
import hashlib
import socket
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from uuid import uuid4

from jarvis.core_goals import GoalCore
from jarvis.paths import ProfilePaths
from jarvis.request import RequestOrigin, RequestSource
from jarvis.device_resources import ResourceSnapshot
from jarvis.scheduler import SchedulerSession
from unittest.mock import AsyncMock, Mock, patch

from jarvis.providers.llama_cpp_adapter import LlamaCppAdapter, LocalModel, LocalSelection, _owns_loopback, memory_demand
from jarvis.providers.provider import MessageRole, ModelCall, ModelMessage, OutputMode, ProviderError, ProviderProblem
from jarvis.providers.provider_catalog import provider_hub


class LocalEngineTests(unittest.IsolatedAsyncioTestCase):
    def test_installed_inventory_uses_gguf_and_ollama_manifest_without_download(self):
        from jarvis.providers.llama_cpp_adapter import discover_local_models
        with tempfile.TemporaryDirectory() as root:
            home = Path(root)
            lm = home / ".lmstudio" / "models"
            lm.mkdir(parents=True)
            first = lm / "assistant.gguf"
            first.write_bytes(b"GGUF-first")
            (lm / "invalid.gguf").write_bytes(b"invalid")
            (lm / "mmproj-vision.gguf").write_bytes(b"GGUF-projector")
            (lm / "split-00001-of-00002.gguf").write_bytes(b"GGUF-shard")
            ollama = home / ".ollama" / "models"
            manifest = ollama / "manifests" / "registry.ollama.ai" / "library" / "other" / "latest"
            manifest.parent.mkdir(parents=True)
            blobs = ollama / "blobs"
            blobs.mkdir()
            payload = b"GGUF-other-model"
            digest = hashlib.sha256(payload).hexdigest()
            blob = blobs / ("sha256-" + digest)
            blob.write_bytes(payload)
            manifest.write_text(json.dumps({"layers": [
                {"mediaType": "application/vnd.ollama.image.model", "digest": "sha256:" + digest, "size": len(payload)}
            ]}))
            (manifest.parent / "secondary").write_bytes(manifest.read_bytes())
            candidates = discover_local_models(home=home, environ={})
            self.assertEqual({c.path for c in candidates}, {first, blob})
            self.assertEqual({c.model_id for c in candidates if c.path == blob}, {"other:latest", "other:secondary"})
            self.assertTrue(all(c.expected_sha == digest for c in candidates if c.path == blob))
            preferred = discover_local_models(home=home, environ={"JARVIS_LLAMA_MODEL": str(first)})
            self.assertEqual(preferred[0].path, first)
            self.assertEqual(len(preferred), 3)

    def test_select_fitting_model_uses_measured_capacity_and_cpu_when_needed(self):
        from jarvis.providers.llama_cpp_adapter import LocalModel, select_local_model
        larger = LocalModel("large", self.model.with_name("large.gguf"), 200)
        smaller = LocalModel("small", self.model.with_name("small.gguf"), 100)
        def measure(candidate, *, cpu_only, cpu_threads, deadline):
            if candidate == larger:
                return (900, 0 if cpu_only else 900)
            return (300, 0 if cpu_only else 300)
        with patch("jarvis.providers.llama_cpp_adapter.discover_local_models", return_value=(larger, smaller)), \
                patch("jarvis.providers.llama_cpp_adapter.measure_candidate", side_effect=measure):
            result = select_local_model(ResourceSnapshot(500, 3000, 500, 500))
            self.assertEqual(result.model, smaller)
            self.assertFalse(result.cpu_only)
            self.assertEqual(result.cpu_threads, min(os.cpu_count() or 1, 3))
            strong_pc = select_local_model(ResourceSnapshot(1200, 8000, 1000, 500))
            self.assertEqual(strong_pc.model, larger)
            self.assertFalse(strong_pc.cpu_only)
            explicit = select_local_model(ResourceSnapshot(1200, 8000, 1000, 500), model_id="small")
            self.assertEqual(explicit.model, smaller)
            cpu = select_local_model(ResourceSnapshot(500, 3000, None, None))
            self.assertEqual(cpu.model, smaller)
            self.assertTrue(cpu.cpu_only)
            with self.assertRaises(ProviderError):
                select_local_model(ResourceSnapshot(50, 3000, 50, 500))
            with self.assertRaises(ProviderError):
                select_local_model(ResourceSnapshot(500, 3000, 500, 500), model_id="missing")

    async def test_cpu_only_admission_uses_same_reservations_without_gpu(self):
        self.probe.sample = lambda: ResourceSnapshot(600, 3000, None, None)
        self.assertIsNone(await self.session.acquire_model_load(
            self.call.request, 90, working_bytes=(120, 1), cpu_threads=4))
        admission = await self.session.acquire_model_load(
            self.call.request, 90, working_bytes=(120, 0), cpu_threads=4)
        self.assertEqual(admission.cpu_threads, 3)
        self.assertIsNone(await self.session.acquire_model_load(self.call.request, 90, working_bytes=(120, 0)))
        admission.release()

    def test_budget_includes_context_compute_and_host_mapped_weights(self):
        mib = 1 << 20
        ram, vram = memory_demand("CUDA0 4168 224 329\nHost 292 0 32\n", 4683074048)
        self.assertGreater(ram, 4683074048 + 324 * mib)
        self.assertGreater(vram, (4168 + 224 + 329) * mib)
        self.assertEqual(memory_demand("Host 10 20 30", 1024, cpu_only=True)[1], 0)
        with self.assertRaises(ProviderError):
            memory_demand("CUDA0 1 2 3\nHost 1 2 3", 1024, cpu_only=True)
        for invalid in ("", "Host 1 2 3", "CUDA0 1 2 3\nCUDA1 1 2 3\nHost 1 2 3",
                        "CUDA0 1 2 X\nHost 1 2 3", "CUDA0 0 0 0\nHost 1 2 3"):
            with self.assertRaises(ProviderError):
                memory_demand(invalid, 4683074048)

    @unittest.skipUnless(os.name == "nt", "Windows TCP owner table")
    def test_windows_local_listener_pid_matches_only_actual_owner(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            port = listener.getsockname()[1]
            self.assertTrue(_owns_loopback(port, os.getpid()))
            self.assertFalse(_owns_loopback(port, 0))

    @unittest.skipUnless(os.name == "nt", "Windows TCP owner table")
    def test_established_connection_checks_exact_server_and_client_ports(self):
        from jarvis.providers.llama_cpp_adapter import _owns_loopback
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            server_port = listener.getsockname()[1]
            with socket.create_connection(("127.0.0.1", server_port), timeout=2) as client:
                accepted, _ = listener.accept()
                with accepted:
                    client_port = client.getsockname()[1]
                    self.assertTrue(_owns_loopback(server_port, os.getpid(), client_port))
                    self.assertFalse(_owns_loopback(server_port, os.getpid(), client_port ^ 1))
                    self.assertFalse(_owns_loopback(server_port, 0, client_port))

    def test_connected_owner_mismatch_sends_neither_key_nor_body(self):
        from jarvis.providers.llama_cpp_adapter import _post_owned
        connection = Mock()
        connection.sock.getsockname.return_value = ("127.0.0.1", 12345)
        connection.sock.getpeername.return_value = ("127.0.0.1", 12346)
        with patch("jarvis.providers.llama_cpp_adapter.http.client.HTTPConnection", return_value=connection), patch(
                "jarvis.providers.llama_cpp_adapter._owns_loopback", return_value=False) as owner:
            with self.assertRaises(ProviderError):
                _post_owned(Mock(pid=77, poll=Mock(return_value=None)), 12346, {"synthetic": True}, "a" * 64)
        owner.assert_called_once_with(12346, 77, 12345)
        connection.connect.assert_called_once()
        connection.request.assert_not_called()
        connection.close.assert_called_once()

    def test_owned_socket_disappears_without_reconnecting(self):
        from jarvis.providers.llama_cpp_adapter import _post_owned
        connection = Mock()
        connection.sock.getsockname.return_value = ("127.0.0.1", 12345)
        connection.sock.getpeername.return_value = ("127.0.0.1", 12346)
        def closed(*args, **kwargs):
            self.assertFalse(connection.auto_open)
            raise http.client.NotConnected()
        connection.request.side_effect = closed
        with patch("jarvis.providers.llama_cpp_adapter.http.client.HTTPConnection", return_value=connection), patch(
                "jarvis.providers.llama_cpp_adapter._owns_loopback", return_value=True):
            with self.assertRaises(ProviderError):
                _post_owned(Mock(pid=77, poll=Mock(return_value=None)), 12346, {"synthetic": True}, "a" * 64)
        connection.connect.assert_called_once()
        connection.request.assert_called_once()
        connection.close.assert_called_once()

    def test_catalog_has_only_one_local_route(self):
        self.assertFalse([route for route in provider_hub().routes() if route.access.value == "local"])
        self.assertEqual([route.model_id for route in provider_hub(local_selection=self.selection).routes()
                          if route.access.value == "local"], [self.selection.model.model_id])

    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.model = Path(directory) / "fixture.gguf"
        self.model.write_bytes(b"GGUF-fixture")
        stat = self.model.stat()
        self.selection = LocalSelection(LocalModel("fixture-installed", self.model, stat.st_size,
                                                    mtime_ns=stat.st_mtime_ns), False)
        self.route = next(r for r in provider_hub(local_selection=self.selection).routes() if r.provider_id == "llama.cpp")
        origin = RequestOrigin(uuid4().hex, "local", "test", RequestSource.TEXT)
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text="Sentetik istem")
        self.call = ModelCall(request, (ModelMessage(MessageRole.USER, request.text),), OutputMode.JSON)
        self.probe = SimpleNamespace(sample=lambda: ResourceSnapshot(600, 3000, 500, 500))
        self.session = SchedulerSession(GoalCore(ProfilePaths(Path(directory) / "test")), catalog=None,
                                        workers={}, verifiers={}, report=lambda _: None,
                                        resource_probe=self.probe)
        self.adapter = LlamaCppAdapter(self.selection).with_admission(self.session.acquire_model_load)
        self.process = Mock(pid=123)
        self.context = self.enterContext(ExitStack())
        def fake(name, replacement):
            return self.context.enter_context(patch("jarvis.providers.llama_cpp_adapter." + name, replacement))
        fake("_runtime", Mock(return_value=(Path("fit"), Path("server"), self.model, {})))
        self.measure = fake("_measure", Mock(return_value=((stat.st_size, stat.st_mtime_ns), (120, 100))))
        self.spawn = fake("subprocess.Popen", Mock(return_value=self.process))
        self.ready = self.context.enter_context(patch.object(LlamaCppAdapter, "_ready", AsyncMock()))
        self.stop = fake("_stop", Mock())
        self.http = fake("_request_owned", AsyncMock(return_value={"model": self.route.model_id,
            "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "{}"}}],
            "usage": {"prompt_tokens": 6, "completion_tokens": 2}}))

    async def invoke(self):
        return await self.adapter.generate(self.route, self.call, credential=None)

    async def test_unknown_or_low_resources_and_active_recording_do_not_start(self):
        for snapshot in (ResourceSnapshot(None, 3000, 500, 500), ResourceSnapshot(119, 3000, 500, 500),
                         ResourceSnapshot(600, 999, 500, 500), ResourceSnapshot(600, 3000, 99, 500),
                         ResourceSnapshot(600, 3000, 500, 0), ResourceSnapshot(600, 3000, None, None)):
            self.probe.sample = lambda: snapshot
            with self.assertRaises(ProviderError) as err:
                await self.invoke()
            self.assertIs(err.exception.problem, ProviderProblem.LOCAL_CAPACITY)
        self.session.set_capture_active(True)
        self.probe.sample = lambda: ResourceSnapshot(600, 3000, 500, 500)
        with self.assertRaises(ProviderError):
            await self.invoke()
        self.spawn.assert_not_called()
        self.http.assert_not_awaited()

    async def test_changed_installed_model_never_starts_or_sends_prompt(self):
        self.model.write_bytes(b"GGUF-changed-weights")
        stat = self.model.stat()
        self.measure.return_value = ((stat.st_size, stat.st_mtime_ns), (120, 100))
        with self.assertRaises(ProviderError) as error:
            await self.invoke()
        self.assertIs(error.exception.problem, ProviderProblem.UNAVAILABLE)
        self.spawn.assert_not_called()
        self.http.assert_not_awaited()

    async def test_cpu_process_threads_match_reserved_cores_and_payload_identity(self):
        self.probe.sample = lambda: ResourceSnapshot(600, 3000, None, None)
        stat = self.model.stat()
        self.measure.return_value = ((stat.st_size, stat.st_mtime_ns), (120, 0))
        selection = LocalSelection(self.selection.model, True, 3)
        self.adapter = LlamaCppAdapter(selection).with_admission(self.session.acquire_model_load)
        result = await self.invoke()
        command = self.spawn.call_args.args[0]
        self.assertEqual(command[command.index("--device") + 1], "none")
        self.assertEqual(command[command.index("--threads") + 1], "3")
        self.assertEqual(command[command.index("--threads-batch") + 1], "3")
        self.assertEqual(result.model_id, self.route.model_id)
        self.assertEqual(self.http.await_args.args[2]["model"], self.route.model_id)

    async def test_cpu_capacity_drop_reduces_threads_before_launch(self):
        self.probe.sample = lambda: ResourceSnapshot(600, 2300, None, None)
        stat = self.model.stat()
        self.measure.return_value = ((stat.st_size, stat.st_mtime_ns), (120, 0))
        selection = LocalSelection(self.selection.model, True, 8)
        self.adapter = LlamaCppAdapter(selection).with_admission(self.session.acquire_model_load)
        result = await self.invoke()
        command = self.spawn.call_args.args[0]
        self.assertEqual(command[command.index("--threads") + 1], "2")
        self.assertEqual(command[command.index("--threads-batch") + 1], "2")
        self.assertEqual(self.measure.call_args.kwargs["cpu_threads"], 2)
        self.assertEqual(result.model_id, self.route.model_id)

    async def test_cpu_refit_cannot_exceed_reserved_memory(self):
        self.probe.sample = lambda: ResourceSnapshot(600, 2300, None, None)
        stat = self.model.stat()
        fingerprint = (stat.st_size, stat.st_mtime_ns)
        self.measure.side_effect = [(fingerprint, (120, 0)), (fingerprint, (121, 0))]
        selection = LocalSelection(self.selection.model, True, 8)
        self.adapter = LlamaCppAdapter(selection).with_admission(self.session.acquire_model_load)
        with self.assertRaises(ProviderError) as error:
            await self.invoke()
        self.assertIs(error.exception.problem, ProviderProblem.LOCAL_CAPACITY)
        self.spawn.assert_not_called()
        self.http.assert_not_awaited()
        admission = await self.session.acquire_model_load(self.call.request, 90, working_bytes=(120, 0))
        self.assertIsNotNone(admission)
        admission.release()

    async def test_no_measurement_never_starts_or_sends_prompt(self):
        self.measure.side_effect = ProviderError(ProviderProblem.LOCAL_CAPACITY)
        with self.assertRaises(ProviderError):
            await self.invoke()
        self.spawn.assert_not_called()
        self.http.assert_not_awaited()

    async def test_reply_does_not_free_lease_before_confirmed_process_exit(self):
        from threading import Event
        entered = Event()
        finished = Event()
        def stop(_):
            entered.set()
            if not finished.wait(5):
                raise OSError("test exit missing")
        self.stop.side_effect = stop
        task = asyncio.create_task(self.invoke())
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 4))
            self.assertFalse(task.done())
            with self.assertRaises(ProviderError) as blocked:
                await self.invoke()
            self.assertIs(blocked.exception.problem, ProviderProblem.LOCAL_CAPACITY)
            self.spawn.assert_called_once()
        finally:
            finished.set()
        self.assertEqual((await task).text, "{}")
        self.assertEqual((await self.invoke()).text, "{}")
        self.assertEqual(self.spawn.call_count, 2)
        command = self.spawn.call_args.args[0]
        self.assertEqual(command[command.index("--threads") + 1], "1")
        self.assertEqual(command[command.index("--threads-batch") + 1], "1")
        payload = self.http.await_args.args[2]
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(payload["messages"][0]["content"], self.call.request.text)

    async def test_cancellation_waits_for_owned_process_exit(self):
        started = asyncio.Event()
        async def waiting(*args, **kwargs):
            started.set()
            await asyncio.Future()
        self.http.side_effect = waiting
        task = asyncio.create_task(self.invoke())
        await asyncio.wait_for(started.wait(), 3)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.stop.assert_called_once_with(self.process)
        self.http.side_effect = None
        self.assertEqual((await self.invoke()).text, "{}")

    async def test_incomplete_or_wrong_model_reply_rejected(self):
        for field, value in (("model", "wrong"), ("choices", [{"finish_reason": "length"}])):
            good = self.http.return_value
            self.http.return_value = dict(good, **{field: value})
            with self.assertRaises(ProviderError) as err:
                await self.invoke()
            self.assertIs(err.exception.problem, ProviderProblem.INVALID_RESPONSE)
            self.http.return_value = good
