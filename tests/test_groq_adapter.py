"""Groq contract and credential-safe transport tests; no real account or model."""

import asyncio
import json
from dataclasses import fields, replace
from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from jarvis.credentials import ProfileSecrets
from jarvis.decision import BrainDecision
from jarvis.wire import brain_output_schema
from jarvis.groq_adapter import GroqAdapter
from jarvis.paths import ProfilePaths
from jarvis.provider import (
    MessageRole, ModelCall, ModelClass, ModelMessage, ModelAccess, OutputMode,
    ProviderError, ProviderProblem,
)
from jarvis.provider_catalog import provider_hub
from jarvis.provider_http import post_json, retry_after_seconds, split_http_response
from jarvis.request import RequestOrigin, RequestSource


class GroqAdapterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.hub = provider_hub()
        self.route = next(route for route in self.hub.routes() if route.provider_id == "groq")
        origin = RequestOrigin(uuid4().hex, "local", "default", RequestSource.TEXT)
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text='Türkçe "örnek" \\ satır\nson')
        self.call = ModelCall(request, (ModelMessage(MessageRole.USER, request.text),))
        self.secret = "synthetic-free-key"

    def response(self, *, model=None, content="Türkçe cevap", finish="stop"):
        return {"model": model if model is not None else self.route.model_id,
                "choices": [{"finish_reason": finish,
                             "message": {"role": "assistant", "content": content}}]}

    async def test_groq_free_route_works_without_local_engine_and_uses_profile_secret(self):
        self.assertEqual(self.route.access, ModelAccess.FREE_REMOTE)
        self.assertEqual(len({(r.provider_id, r.model_id) for r in self.hub.routes()}), len(self.hub.routes()))
        with tempfile.TemporaryDirectory() as directory:
            profile = ProfilePaths(Path(directory) / "default")
            transport = AsyncMock(return_value=self.response())
            with patch("jarvis.groq_adapter.post_json", transport), patch(
                    "jarvis.llama_cpp_adapter._request_owned", new_callable=AsyncMock) as local:
                with self.assertRaises(ProviderError) as error:
                    await self.hub.generate(self.call, profile=profile, provider_id="groq",
                                            model_id=self.route.model_id)
                self.assertIs(error.exception.problem, ProviderProblem.CREDENTIAL_MISSING)
                transport.assert_not_awaited()
                ProfileSecrets(profile).write("groq", self.secret)
                reply = await self.hub.generate(self.call, profile=profile, provider_id="groq",
                                                model_id=self.route.model_id)
                self.assertEqual(reply.text, "Türkçe cevap")
                local.assert_not_awaited()
                url, payload = transport.await_args.args
                self.assertEqual(url, "https://api.groq.com/openai/v1/chat/completions")
                self.assertEqual(payload["messages"][0]["content"], self.call.request.text)
                self.assertNotIn("service_tier", payload)
                self.assertIs(payload["stream"], False)
                self.assertEqual(transport.await_args.kwargs["credential"], self.secret)

    async def test_explicit_comparison_settings_preserve_default_and_wire_contract(self):
        call = replace(self.call, output=OutputMode.JSON)
        transport = AsyncMock(return_value=self.response(content='{"yanit":"merhaba"}'))
        with patch("jarvis.groq_adapter.post_json", transport):
            for budget, effort in ((2048, None), (4096, None), (4096, "low"), (4096, "high")):
                with self.subTest(budget=budget, effort=effort):
                    adapter = GroqAdapter(max_completion_tokens=budget, reasoning_effort=effort)
                    await adapter.generate(self.route, call, credential=self.secret)
                    payload = transport.await_args.args[1]
                    self.assertEqual(payload["max_completion_tokens"], budget)
                    self.assertEqual(payload.get("reasoning_effort"), effort)
                    self.assertEqual("reasoning_effort" in payload, effort is not None)
                    self.assertEqual(payload["response_format"], {"type": "json_object"})
                    self.assertNotIn("service_tier", payload)
                    self.assertEqual(payload["messages"][-1]["content"], call.request.text)
            await GroqAdapter().generate(self.route, call, credential=self.secret)
            self.assertEqual(transport.await_args.args[1]["max_completion_tokens"], 2048)
            self.assertNotIn("reasoning_effort", transport.await_args.args[1])
        for kwargs in ({"max_completion_tokens": True}, {"max_completion_tokens": 65536},
                       {"reasoning_effort": "xhigh"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                GroqAdapter(**kwargs)

    async def test_strict_brain_schema_is_opt_in_and_uses_canonical_fields(self):
        route = self.hub.route_for(ModelClass.BRAIN, provider_id="groq",
                                   model_id="openai/gpt-oss-20b")
        call = replace(self.call, output=OutputMode.JSON, task_class=ModelClass.BRAIN)
        schema = brain_output_schema()
        self.assertEqual(set(schema["properties"]["payload"]["properties"]),
                         {item.name for item in fields(BrainDecision)} - {"request"})
        def assert_closed(node):
            if isinstance(node, dict):
                if node.get("type") == "object":
                    self.assertIs(node["additionalProperties"], False)
                    self.assertEqual(set(node["required"]), set(node["properties"]))
                for value in node.values():
                    assert_closed(value)
            elif isinstance(node, list):
                for value in node:
                    assert_closed(value)
        assert_closed(schema)
        self.assertNotIn(self.call.request.request_id, json.dumps(schema))
        self.assertNotIn(self.call.request.text, json.dumps(schema))
        adapter = GroqAdapter(strict_brain_schema=True)
        transport = AsyncMock(return_value=self.response(model=route.model_id, content='{"test":true}'))
        with patch("jarvis.groq_adapter.post_json", transport):
            await adapter.generate(route, call, credential=self.secret)
            strict_payload = transport.await_args.args[1]
            self.assertEqual(strict_payload["response_format"], {"type": "json_schema",
                "json_schema": {"name": "brain_decision", "strict": True, "schema": schema}})
            await GroqAdapter().generate(route, call, credential=self.secret)
            baseline = transport.await_args.args[1]
            self.assertEqual({key: value for key, value in strict_payload.items()
                              if key != "response_format"},
                             {key: value for key, value in baseline.items()
                              if key != "response_format"})
            for invalid_call in (self.call, replace(call, task_class=ModelClass.RESEARCH)):
                with self.assertRaises(ProviderError) as error:
                    await adapter.generate(route, invalid_call, credential=self.secret)
                self.assertIs(error.exception.problem, ProviderProblem.CLASS_UNSUPPORTED)
            self.assertEqual(transport.await_count, 2)

    async def test_groq_json_and_invalid_response(self):
        adapter = GroqAdapter()
        call = replace(self.call, output=OutputMode.JSON)
        transport = AsyncMock(return_value=self.response(content='{"yanit":"merhaba"}'))
        with patch("jarvis.groq_adapter.post_json", transport):
            reply = await adapter.generate(self.route, call, credential=self.secret)
            self.assertEqual(json.loads(reply.text), {"yanit": "merhaba"})
            self.assertEqual(transport.await_args.args[1]["response_format"], {"type": "json_object"})
            for bad in (self.response(content="not json"), self.response(model="other"),
                        self.response(finish="length"), {"choices": []}):
                transport.return_value = bad
                with self.assertRaises(ProviderError) as error:
                    await adapter.generate(self.route, call, credential=self.secret)
                self.assertIs(error.exception.problem, ProviderProblem.INVALID_RESPONSE)
            with self.assertRaises(ProviderError):
                await adapter.generate(self.route, call, credential="injected\nheader")

    async def test_cloud_http_key_is_stdin_only_and_http_errors_are_safe(self):
        class Child:
            def __init__(self, output):
                self.output = output
                self.returncode = None
                self.data = None

            async def communicate(self, data):
                self.data = data
                self.returncode = 0
                return self.output, b""

        payload = {"message": self.call.request.text}
        child = Child(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{"ok":true}\n200')
        launch = AsyncMock(return_value=child)
        with patch("jarvis.provider_http.asyncio.create_subprocess_exec", launch):
            self.assertEqual(await post_json("https://api.groq.com/openai/v1/chat/completions",
                                           payload, timeout=10, credential=self.secret), {"ok": True})
            args = launch.await_args.args
            self.assertNotIn(self.secret, str(args))
            self.assertNotIn(self.call.request.text, str(args))
            self.assertIn("--config", args)
            self.assertIn("=https", args)
            self.assertNotIn("--location", args)
            self.assertNotIn("--insecure", args)
            self.assertIn(b"Authorization: Bearer " + self.secret.encode(), child.data)
            self.assertIn(b"data-binary = ", child.data)
            with self.assertRaises(ProviderError):
                await post_json("http://127.0.0.1:1234", payload, timeout=10, credential=self.secret)
            with self.assertRaises(ProviderError):
                await post_json("https://api.groq.com/openai/v1/chat/completions", payload,
                                timeout=10, credential="bad\nheader")
            self.assertEqual(launch.await_count, 1)
            gemini = Child(b'HTTP/2 200\r\n\r\n{"ok":true}\n200')
            launch.return_value = gemini
            await post_json("https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
                            payload, timeout=10, credential=self.secret)
            self.assertIn(b"x-goog-api-key: " + self.secret.encode(), gemini.data)
            self.assertNotIn(b"Authorization:", gemini.data)
            self.assertNotIn(self.secret, str(launch.await_args.args))
            with self.assertRaises(ProviderError):
                await post_json("https://example.com/collect", payload, timeout=10, credential=self.secret)
            self.assertEqual(launch.await_count, 2)
            cf = Child(b'HTTP/2 200\r\n\r\n{"ok":true}\n200')
            launch.return_value = cf
            cf_url = "https://api.cloudflare.com/client/v4/accounts/" + "a" * 32 + "/ai/v1/chat/completions"
            await post_json(cf_url, payload, timeout=10, credential=self.secret)
            self.assertIn(b"Authorization: Bearer " + self.secret.encode(), cf.data)
            self.assertNotIn(self.secret, str(launch.await_args.args))
            with self.assertRaises(ProviderError):
                await post_json(cf_url + "?gateway=paid", payload, timeout=10, credential=self.secret)
            self.assertEqual(launch.await_count, 3)
            launch.return_value = Child(b'HTTP/2 429\r\nRetry-After: 17\r\n\r\n{"error":"private"}\n429')
            with self.assertRaises(ProviderError) as error:
                await post_json("https://api.groq.com/openai/v1/chat/completions", payload,
                                timeout=10, credential=self.secret)
            self.assertIs(error.exception.problem, ProviderProblem.RATE_LIMITED)
            self.assertNotIn("private", str(error.exception))
            self.assertEqual(error.exception.retry_after, 17)
            for status, problem in ((401, ProviderProblem.AUTH_REJECTED),
                                    (403, ProviderProblem.AUTH_REJECTED),
                                    (503, ProviderProblem.TRANSIENT),
                                    (404, ProviderProblem.UNAVAILABLE)):
                launch.return_value = Child(
                    f"HTTP/2 {status}\r\nRetry-After: 9\r\n\r\nprivate\n{status}".encode())
                with self.assertRaises(ProviderError) as error:
                    await post_json("https://api.groq.com/openai/v1/chat/completions",
                                    payload, timeout=10, credential=self.secret)
                self.assertIs(error.exception.problem, problem)
                self.assertEqual(error.exception.retry_after,
                                 9 if problem is ProviderProblem.TRANSIENT else None)

    def test_retry_after_and_interim_headers(self):
        now = datetime(2026, 12, 10, 19, 0, tzinfo=timezone.utc)
        self.assertEqual(retry_after_seconds(b"15"), 15)
        self.assertEqual(retry_after_seconds(b"Thu, 10 Dec 2026 19:00:30 GMT", now=now), 30)
        self.assertEqual(retry_after_seconds(b"Thu, 10 Dec 2026 18:00:00 GMT", now=now), 0)
        for invalid in (b"-1", b"private", b"1.5", b"9" * 129):
            self.assertIsNone(retry_after_seconds(invalid))
        raw = (b"HTTP/1.1 100 Continue\r\n\r\n"
               b"HTTP/2 429\r\nretry-after: 5\r\nRetry-After: 11\r\n\r\n{}")
        self.assertEqual(split_http_response(raw, b"429"), (b"{}", 11))
        with self.assertRaises(ProviderError):
            split_http_response(raw, b"200")

    async def test_openai_reported_token_counts(self):
        from jarvis.openai_chat import chat_reply
        response = self.response()
        response["usage"] = {"prompt_tokens": 30, "completion_tokens": 15,
                             "total_tokens": 45, "completion_tokens_details": {"reasoning_tokens": 5}}
        reply = chat_reply(self.route, self.call, response)
        self.assertEqual(reply.usage.fields(), {"input_tokens": 30, "output_tokens": 15,
            "total_tokens": 45, "reasoning_tokens": 5})
        response["usage"] = {"prompt_tokens": -1, "completion_tokens": "secret",
                             "total_tokens": True, "completion_tokens_details": []}
        self.assertTrue(all(value is None for value in chat_reply(
            self.route, self.call, response).usage.fields().values()))
