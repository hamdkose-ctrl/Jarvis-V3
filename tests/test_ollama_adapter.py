"""Real loopback HTTP transport; fixture output is never live LLM evidence."""

import asyncio
import io
import json
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from tempfile import TemporaryDirectory
from pathlib import Path
from datetime import datetime, timezone
from uuid import uuid4
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

from jarvis.__main__ import text_session

from jarvis.core_goals import GoalCore
from jarvis.paths import ProfilePaths
from jarvis.ollama_adapter import OllamaAdapter
from jarvis.provider_catalog import provider_hub
from jarvis.provider import (
    MessageRole, ModelCall, ModelMessage, OutputMode, ProviderError, ProviderProblem,
)
from jarvis.request import RequestOrigin, RequestSource
from jarvis.resource_probe import ResourceSnapshot
from jarvis.scheduler import SchedulerSession


class OllamaTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.remote = False
        self.linger = False
        self.resident = False
        self.reply = "Merhaba, nasıl yardımcı olabilirim?"
        self.bad_reply = False
        self.delay = False
        self.chat_started = asyncio.Event()
        self.disconnected = asyncio.Event()
        self.handlers = set()
        self.server = await asyncio.start_server(self.serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        self.route = next(route for route in provider_hub().routes() if route.provider_id == "ollama")
        origin = RequestOrigin(uuid4().hex, "local", "test", RequestSource.TEXT)
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text="Türkçe deneme")
        self.call = ModelCall(request, (ModelMessage(MessageRole.USER, request.text),))

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        for task in tuple(self.handlers):
            task.cancel()
        await asyncio.gather(*tuple(self.handlers), return_exceptions=True)

    async def serve(self, reader, writer):
        task = asyncio.current_task()
        self.handlers.add(task)
        try:
            header = await reader.readuntil(b"\r\n\r\n")
            lines = header.decode("ascii").split("\r\n")
            path = lines[0].split()[1]
            size = next((int(line.split(":", 1)[1]) for line in lines
                         if line.lower().startswith("content-length:")), 0)
            payload = json.loads(await reader.readexactly(size)) if size else {}
            self.requests.append((path, payload))
            if path == "/api/show":
                response = {"details": {"format": "gguf"}, "model_info": {"general.architecture": "qwen2"}}
                if self.remote:
                    response["remote_host"] = "https://example.invalid"
            elif path == "/api/ps":
                response = {"models": [{"name": self.route.model_id, "size_vram": 32}] if self.resident else []}
            elif path == "/api/chat":
                self.resident = self.linger
                self.chat_started.set()
                if self.delay:
                    # Windows Proactor sockets can report a peer closing its
                    # connection as a reset instead of a graceful EOF.
                    try:
                        remaining = await reader.read()
                    except (ConnectionResetError, ConnectionAbortedError):
                        self.disconnected.set()
                    else:
                        if remaining == b"":
                            self.disconnected.set()
                    return
                response = {"model": self.route.model_id, "done": True, "done_reason": "stop",
                            "message": {"role": "assistant", "content": self.reply},
                            "prompt_eval_count": 8, "eval_count": 13}
                if self.bad_reply:
                    response["done"] = False
            else:
                response = {"error": "unknown route"}
            data = json.dumps(response, ensure_ascii=False).encode("utf-8")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: "
                         + str(len(data)).encode("ascii") + b"\r\n\r\n" + data)
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            self.handlers.discard(task)

    async def test_managed_ollama_without_verified_working_memory_never_submits_chat(self):
        probe = SimpleNamespace(sample=lambda: ResourceSnapshot(1000, 3000, 500, 500))
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        session = SchedulerSession(GoalCore(ProfilePaths(Path(folder.name) / "test")),
                                   catalog=None, workers={}, verifiers={}, report=lambda _: None,
                                   resource_probe=probe)
        adapter = OllamaAdapter(port=self.port, timeout=10).with_admission(session.acquire_model_load)
        for self.resident in (False, True):
            with self.assertRaises(ProviderError) as denied:
                await adapter.generate(self.route, self.call, credential=None)
            self.assertIs(denied.exception.problem, ProviderProblem.LOCAL_CAPACITY)
        self.assertFalse(self.chat_started.is_set())
        self.assertTrue(all("messages" not in payload for _, payload in self.requests))

    async def test_application_managed_local_refusal_does_not_send_user_input(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        profile = ProfilePaths(Path(folder.name) / "test")
        catalog = provider_hub()
        binding = next(item for item in catalog.bindings if item.route == self.route)
        hub = replace(catalog, bindings=(replace(binding, adapter=OllamaAdapter(port=self.port)),),
                      alternatives=())

        def run():
            output = io.StringIO()
            with patch("sys.stdin", io.StringIO("Bana bir renk söyle\n")), redirect_stdout(output):
                code = text_session(profile, perf_counter(), hub=hub, route=self.route)
            return code, output.getvalue()

        code, output = await asyncio.wait_for(asyncio.to_thread(run), 10)
        self.assertEqual(code, 0)
        self.assertIn("Yerel model başlatılmadı", output)
        self.assertEqual([path for path, _ in self.requests], ["/api/show"])
        self.assertFalse(self.chat_started.is_set())

    def with_test_working_memory(self, session):
        # Controlled fixture: real Ollama cannot supply this working budget.
        async def admit(request, port, timeout, *, working_bytes):
            self.assertIsNone(working_bytes)
            return await session.acquire_model_load(request, port, timeout, working_bytes=(120, 100))
        return OllamaAdapter(port=self.port, timeout=10).with_admission(admit)

    async def test_managed_capacity_accounts_for_full_ram_and_capture(self):
        probe = SimpleNamespace(sample=lambda: ResourceSnapshot(free, 3000, 200, 500))
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        session = SchedulerSession(GoalCore(ProfilePaths(Path(folder.name) / "test")),
                                   catalog=None, workers={}, verifiers={}, report=lambda _: None,
                                   resource_probe=probe)
        adapter = self.with_test_working_memory(session)
        for free in (None, 80, 119):
            with self.assertRaises(ProviderError) as denied:
                await adapter.generate(self.route, self.call, credential=None)
            self.assertIs(denied.exception.problem, ProviderProblem.LOCAL_CAPACITY)
        free = 120
        session.set_capture_active(True)
        with self.assertRaises(ProviderError):
            await adapter.generate(self.route, self.call, credential=None)
        self.assertFalse(self.chat_started.is_set())
        session.set_capture_active(False)
        reply = await adapter.generate(self.route, self.call, credential=None)
        self.assertEqual(reply.text, self.reply)
        self.assertEqual([path for path, _ in self.requests].count("/api/chat"), 1)

    async def test_cold_local_load_checks_cpu_gpu_and_vram_before_sending_prompt(self):
        probe = SimpleNamespace(sample=lambda: snapshot)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        session = SchedulerSession(GoalCore(ProfilePaths(Path(folder.name) / 'test')), catalog=None,
                                   workers={}, verifiers={}, report=lambda _: None, resource_probe=probe)
        adapter = self.with_test_working_memory(session)
        for snapshot in (
            ResourceSnapshot(500, None, 100, 500),  # missing CPU observation
            ResourceSnapshot(500, 999, 100, 500),  # no one-core equivalent free
            ResourceSnapshot(500, 3000, None, None),  # unknown placement budget
            ResourceSnapshot(500, 3000, 99, 500),  # full test workload needs 100 bytes
            ResourceSnapshot(500, 3000, 100, 0),  # busy GPU
        ):
            with self.assertRaises(ProviderError) as denied:
                await adapter.generate(self.route, self.call, credential=None)
            self.assertIs(denied.exception.problem, ProviderProblem.LOCAL_CAPACITY)
            self.assertFalse(self.chat_started.is_set())
        readings = iter((ResourceSnapshot(500, None, 100, 500),
                         ResourceSnapshot(500, 1000, 100, 10)))
        probe.sample = lambda: next(readings)
        reply = await adapter.generate(self.route, self.call, credential=None)
        self.assertEqual(reply.text, self.reply)
        self.assertEqual([path for path, _ in self.requests].count("/api/chat"), 1)

    async def test_model_lease_survives_reply_and_residency_never_replaces_working_demand(self):
        probe = SimpleNamespace(sample=lambda: ResourceSnapshot(500, 3000, 100, 500))
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        session = SchedulerSession(GoalCore(ProfilePaths(Path(folder.name) / 'test')), catalog=None,
                                   workers={}, verifiers={}, report=lambda _: None, resource_probe=probe)
        adapter = self.with_test_working_memory(session)
        self.linger = True
        await adapter.generate(self.route, self.call, credential=None)
        with self.assertRaises(ProviderError) as still_loaded:
            await adapter.generate(self.route, self.call, credential=None)
        self.assertIs(still_loaded.exception.problem, ProviderProblem.LOCAL_CAPACITY)
        self.assertEqual([path for path, _ in self.requests].count("/api/chat"), 1)
        self.resident = False
        self.linger = False
        probe.sample = lambda: ResourceSnapshot(500, 3000, 32, 500)
        with self.assertRaises(ProviderError) as too_little_vram:
            await adapter.generate(self.route, self.call, credential=None)
        self.assertIs(too_little_vram.exception.problem, ProviderProblem.LOCAL_CAPACITY)
        self.assertEqual([path for path, _ in self.requests].count("/api/chat"), 1)
        probe.sample = lambda: ResourceSnapshot(500, 3000, 100, 500)
        reply = await adapter.generate(self.route, self.call, credential=None)
        self.assertEqual(reply.text, self.reply)
        self.assertEqual([path for path, _ in self.requests].count("/api/chat"), 2)

    async def test_cancelled_client_does_not_prove_managed_model_released(self):
        probe = SimpleNamespace(sample=lambda: ResourceSnapshot(500, 3000, 100, 500))
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        session = SchedulerSession(GoalCore(ProfilePaths(Path(folder.name) / 'test')), catalog=None,
                                   workers={}, verifiers={}, report=lambda _: None, resource_probe=probe)
        adapter = self.with_test_working_memory(session)
        self.delay = True
        request = asyncio.create_task(adapter.generate(self.route, self.call, credential=None))
        try:
            await asyncio.wait_for(self.chat_started.wait(), 3)
            with self.assertRaises(ProviderError) as active:
                await adapter.generate(self.route, self.call, credential=None)
            self.assertIs(active.exception.problem, ProviderProblem.LOCAL_CAPACITY)
        finally:
            request.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await request
        await asyncio.wait_for(self.disconnected.wait(), 3)
        self.delay = False
        with self.assertRaises(ProviderError) as unsafe_retry:
            await adapter.generate(self.route, self.call, credential=None)
        self.assertIs(unsafe_retry.exception.problem, ProviderProblem.LOCAL_CAPACITY)
        self.assertEqual([path for path, _ in self.requests].count("/api/chat"), 1)

    async def test_real_http_text_and_json_contract(self):
        adapter = OllamaAdapter(port=self.port, timeout=10)
        reply = await adapter.generate(self.route, self.call, credential=None)
        self.assertEqual(reply.text, self.reply)
        self.assertEqual([path for path, _ in self.requests], ["/api/show", "/api/chat"])
        self.assertNotIn("messages", self.requests[0][1])
        self.assertEqual(self.requests[1][1]["messages"][0]["content"], "Türkçe deneme")
        self.assertIs(self.requests[1][1]["stream"], False)
        self.assertEqual(self.requests[1][1]["keep_alive"], 0)
        self.assertEqual(reply.usage.fields(), {"input_tokens": 8, "output_tokens": 13,
            "total_tokens": None, "reasoning_tokens": None})
        self.reply = '{"yanit":"merhaba"}'
        call = ModelCall(self.call.request, self.call.messages, OutputMode.JSON)
        await adapter.generate(self.route, call, credential=None)
        self.assertEqual(self.requests[-1][1]["format"], "json")
        self.reply = "not-json"
        with self.assertRaises(ProviderError) as error:
            await adapter.generate(self.route, call, credential=None)
        self.assertIs(error.exception.problem, ProviderProblem.INVALID_RESPONSE)

    async def test_remote_model_and_incomplete_output_rejected(self):
        adapter = OllamaAdapter(port=self.port, timeout=10)
        self.remote = True
        with self.assertRaises(ProviderError) as error:
            await adapter.generate(self.route, self.call, credential=None)
        self.assertIs(error.exception.problem, ProviderProblem.UNAVAILABLE)
        self.assertEqual([path for path, _ in self.requests], ["/api/show"])
        self.remote = False
        self.bad_reply = True
        with self.assertRaises(ProviderError) as error:
            await adapter.generate(self.route, self.call, credential=None)
        self.assertIs(error.exception.problem, ProviderProblem.INVALID_RESPONSE)

    async def test_timeout_and_cancellation_close_client_connection(self):
        self.delay = True
        adapter = OllamaAdapter(port=self.port, timeout=5)
        timed = asyncio.create_task(adapter.generate(self.route, self.call, credential=None))
        try:
            # Establish that the deadline really interrupts the chat request,
            # not startup or metadata discovery.
            await asyncio.wait_for(self.chat_started.wait(), 5)
            with self.assertRaises(ProviderError) as error:
                await timed
            self.assertIs(error.exception.problem, ProviderProblem.TIMEOUT)
            await asyncio.wait_for(self.disconnected.wait(), 5)
        finally:
            if not timed.done():
                timed.cancel()
            await asyncio.gather(timed, return_exceptions=True)
        self.chat_started.clear()
        self.disconnected.clear()
        task = asyncio.create_task(OllamaAdapter(port=self.port, timeout=20).generate(
            self.route, self.call, credential=None))
        try:
            await asyncio.wait_for(self.chat_started.wait(), 10)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(self.disconnected.wait(), 5)
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
