"""10.4 local engine admission and process lifetime."""
import asyncio
import http.client
import os
import socket
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from uuid import uuid4

from jarvis.core_goals import GoalCore
from jarvis.paths import ProfilePaths
from jarvis.request import RequestOrigin, RequestSource
from jarvis.resource_probe import ResourceSnapshot
from jarvis.scheduler import SchedulerSession
from unittest.mock import AsyncMock, Mock, patch

from jarvis.llama_cpp_adapter import LlamaCppAdapter, _owns_loopback, memory_demand
from jarvis.provider import MessageRole, ModelCall, ModelClass, ModelMessage, OutputMode, ProviderError, ProviderProblem
from jarvis.provider_catalog import provider_hub


class LocalEngineTests(unittest.IsolatedAsyncioTestCase):
    def test_budget_includes_context_compute_and_host_mapped_weights(self):
        mib = 1 << 20
        ram, vram = memory_demand("CUDA0 4168 224 329\nHost 292 0 32\n", 4683074048)
        self.assertGreater(ram, 4683074048 + 324 * mib)
        self.assertGreater(vram, (4168 + 224 + 329) * mib)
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
        from jarvis.llama_cpp_adapter import _owns_loopback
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
        from jarvis.llama_cpp_adapter import _post_owned
        connection = Mock()
        connection.sock.getsockname.return_value = ("127.0.0.1", 12345)
        connection.sock.getpeername.return_value = ("127.0.0.1", 12346)
        with patch("jarvis.llama_cpp_adapter.http.client.HTTPConnection", return_value=connection), patch(
                "jarvis.llama_cpp_adapter._owns_loopback", return_value=False) as owner:
            with self.assertRaises(ProviderError):
                _post_owned(Mock(pid=77, poll=Mock(return_value=None)), 12346, {"synthetic": True}, "a" * 64)
        owner.assert_called_once_with(12346, 77, 12345)
        connection.connect.assert_called_once()
        connection.request.assert_not_called()
        connection.close.assert_called_once()

    def test_owned_socket_disappears_without_reconnecting(self):
        from jarvis.llama_cpp_adapter import _post_owned
        connection = Mock()
        connection.sock.getsockname.return_value = ("127.0.0.1", 12345)
        connection.sock.getpeername.return_value = ("127.0.0.1", 12346)
        def closed(*args, **kwargs):
            self.assertFalse(connection.auto_open)
            raise http.client.NotConnected()
        connection.request.side_effect = closed
        with patch("jarvis.llama_cpp_adapter.http.client.HTTPConnection", return_value=connection), patch(
                "jarvis.llama_cpp_adapter._owns_loopback", return_value=True):
            with self.assertRaises(ProviderError):
                _post_owned(Mock(pid=77, poll=Mock(return_value=None)), 12346, {"synthetic": True}, "a" * 64)
        connection.connect.assert_called_once()
        connection.request.assert_called_once()
        connection.close.assert_called_once()

    def test_catalog_has_only_one_local_route(self):
        self.assertEqual([route.provider_id for route in provider_hub().routes()
                          if route.access.value == "local"], ["llama.cpp"])

    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.model = Path(directory) / "fixture.gguf"
        self.model.write_bytes(b"GGUF-fixture")
        stat = self.model.stat()
        self.route = next(r for r in provider_hub().routes() if r.provider_id == "llama.cpp")
        origin = RequestOrigin(uuid4().hex, "local", "test", RequestSource.TEXT)
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text="Sentetik istem")
        self.call = ModelCall(request, (ModelMessage(MessageRole.USER, request.text),), OutputMode.JSON)
        self.probe = SimpleNamespace(sample=lambda: ResourceSnapshot(600, 3000, 500, 500))
        self.session = SchedulerSession(GoalCore(ProfilePaths(Path(directory) / "test")), catalog=None,
                                        workers={}, verifiers={}, report=lambda _: None,
                                        resource_probe=self.probe)
        self.adapter = LlamaCppAdapter().with_admission(self.session.acquire_model_load)
        self.process = Mock(pid=123)
        self.context = self.enterContext(ExitStack())
        def fake(name, replacement):
            return self.context.enter_context(patch("jarvis.llama_cpp_adapter." + name, replacement))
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


    async def test_research_counts_template_once_and_caps_generation_on_same_engine(self):
        self.call = replace(self.call, task_class=ModelClass.RESEARCH)
        good = dict(self.http.return_value,
                    usage={"prompt_tokens": 2048, "completion_tokens": 2, "total_tokens": 2050})
        self.http.side_effect = [{"object": "response.input_tokens", "input_tokens": 2048}, good]
        result = await self.invoke()
        self.assertEqual(result.text, "{}")
        self.spawn.assert_called_once()
        self.stop.assert_called_once_with(self.process)
        self.assertEqual(self.http.await_count, 2)
        count, generate = self.http.await_args_list
        self.assertEqual(count.kwargs, {"endpoint": "/v1/chat/completions/input_tokens"})
        self.assertEqual(count.args[:2], generate.args[:2])
        self.assertEqual(count.args[3], generate.args[3])
        self.assertEqual(generate.args[2], dict(count.args[2], max_tokens=2047))
        self.assertEqual(generate.kwargs, {})

    async def test_research_context_limit_and_invalid_count_never_generate(self):
        self.call = replace(self.call, task_class=ModelClass.RESEARCH)
        for response, problem in (
            ({"object": "response.input_tokens", "input_tokens": 3072}, ProviderProblem.CONTEXT_LIMIT),
            ({"object": "response.input_tokens", "input_tokens": 4096}, ProviderProblem.CONTEXT_LIMIT),
            ({"object": "response.input_tokens", "input_tokens": True}, ProviderProblem.INVALID_RESPONSE),
            ({"object": "response.input_tokens", "input_tokens": 0}, ProviderProblem.INVALID_RESPONSE),
            ({"input_tokens": 100}, ProviderProblem.INVALID_RESPONSE),
        ):
            self.http.reset_mock()
            self.http.return_value = response
            with self.subTest(response=response), self.assertRaises(ProviderError) as err:
                await self.invoke()
            self.assertIs(err.exception.problem, problem)
            self.http.assert_awaited_once()
            self.assertEqual(self.http.await_args.kwargs, {"endpoint": "/v1/chat/completions/input_tokens"})
        self.assertEqual(self.stop.call_count, 5)
        # The exact minimum is permitted; no second model or hidden retry.
        self.http.reset_mock()
        self.http.side_effect = [{"object": "response.input_tokens", "input_tokens": 3071},
                                 {"model": self.route.model_id,
                                  "choices": [{"finish_reason": "stop", "message": {
                                      "role": "assistant", "content": "{}"}}],
                                  "usage": {"prompt_tokens": 3071, "completion_tokens": 2,
                                            "total_tokens": 3073}}]
        self.assertEqual((await self.invoke()).text, "{}")
        self.assertEqual(self.http.await_args.args[2]["max_tokens"], 1024)

    async def test_research_generation_usage_must_match_actual_preflight_and_budget(self):
        self.call = replace(self.call, task_class=ModelClass.RESEARCH)
        valid = {"prompt_tokens": 2048, "completion_tokens": 2, "total_tokens": 2050}
        for usage in (valid | {"prompt_tokens": 2047},
                      valid | {"completion_tokens": 2048, "total_tokens": 4096},
                      valid | {"completion_tokens": True},
                      valid | {"prompt_tokens": None},
                      valid | {"completion_tokens": 0, "total_tokens": 2048},
                      valid | {"total_tokens": 2051},
                      {key: value for key, value in valid.items() if key != "total_tokens"}):
            self.http.reset_mock()
            self.http.side_effect = [{"object": "response.input_tokens", "input_tokens": 2048},
                                     dict(self.http.return_value, usage=usage)]
            with self.subTest(usage=usage), self.assertRaises(ProviderError) as err:
                await self.invoke()
            self.assertIs(err.exception.problem, ProviderProblem.INVALID_RESPONSE)
            self.assertEqual(self.http.await_count, 2)
        self.assertEqual(self.spawn.call_count, 7)
        self.assertEqual(self.stop.call_count, 7)

    def test_token_count_endpoint_uses_same_peer_fence(self):
        from jarvis.llama_cpp_adapter import _post_owned
        connection = Mock()
        connection.sock.getsockname.return_value = ("127.0.0.1", 12345)
        connection.sock.getpeername.return_value = ("127.0.0.1", 12346)
        with patch("jarvis.llama_cpp_adapter.http.client.HTTPConnection", return_value=connection), patch(
                "jarvis.llama_cpp_adapter._owns_loopback", return_value=False):
            with self.assertRaises(ProviderError):
                _post_owned(Mock(pid=77, poll=Mock(return_value=None)), 12346,
                            {"synthetic": True}, "a" * 64,
                            endpoint="/v1/chat/completions/input_tokens")
            connection.request.assert_not_called()
