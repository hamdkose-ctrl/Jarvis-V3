"""Gemini protocol and protected profile key isolation; synthetic responses."""

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from jarvis.credentials import ProfileSecrets
from jarvis.gemini_adapter import GeminiAdapter
from jarvis.paths import ProfilePaths
from jarvis.provider import (
    MessageRole, ModelCall, ModelMessage, OutputMode, ProviderError, ProviderProblem,
)
from jarvis.provider_catalog import provider_hub
from jarvis.request import RequestOrigin, RequestSource


class GeminiAdapterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.hub = provider_hub()
        self.route = next(route for route in self.hub.routes() if route.provider_id == "gemini")
        origin = RequestOrigin(uuid4().hex, "local", "default", RequestSource.TEXT)
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text="Merhaba")
        self.call = ModelCall(request, (ModelMessage(MessageRole.SYSTEM, "Türkçe yanıtla"),
                                        ModelMessage(MessageRole.USER, request.text)))
        self.secret = "synthetic-gemini-key"

    def response(self, *, text="Merhaba", model=None, finish="STOP", parts=None):
        return {"modelVersion": self.route.model_id if model is None else model,
                "candidates": [{"finishReason": finish, "content": {"role": "model",
                    "parts": [{"text": text}] if parts is None else parts}}]}

    async def test_gemini_free_route_uses_own_profile_key(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = ProfilePaths(Path(directory) / "default")
            ProfileSecrets(profile).write("groq", "different-provider-key")
            transport = AsyncMock(return_value=self.response())
            with patch("jarvis.gemini_adapter.post_json", transport), patch(
                    "jarvis.groq_adapter.post_json", new_callable=AsyncMock) as groq:
                with self.assertRaises(ProviderError) as error:
                    await self.hub.generate(self.call, profile=profile,
                        provider_id="gemini", model_id=self.route.model_id)
                self.assertIs(error.exception.problem, ProviderProblem.CREDENTIAL_MISSING)
                transport.assert_not_awaited()
                ProfileSecrets(profile).write("gemini", self.secret)
                reply = await self.hub.generate(self.call, profile=profile,
                    provider_id="gemini", model_id=self.route.model_id)
                self.assertEqual(reply.text, "Merhaba")
                url, payload = transport.await_args.args
                self.assertEqual(url, "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent")
                self.assertEqual(payload["systemInstruction"], {"parts": [{"text": "Türkçe yanıtla"}]})
                self.assertEqual(payload["contents"], [{"role": "user", "parts": [{"text": "Merhaba"}]}])
                self.assertNotIn("tools", payload)
                self.assertEqual(transport.await_args.kwargs["credential"], self.secret)
                groq.assert_not_awaited()

    async def test_gemini_json_and_invalid_response(self):
        call = replace(self.call, output=OutputMode.JSON)
        adapter = GeminiAdapter()
        transport = AsyncMock(return_value=self.response(parts=[
            {"text": "hidden", "thought": True}, {"text": '{"ok":'}, {"text": 'true}'}]))
        with patch("jarvis.gemini_adapter.post_json", transport):
            reply = await adapter.generate(self.route, call, credential=self.secret)
            self.assertEqual(reply.text, '{"ok":true}')
            self.assertEqual(transport.await_args.args[1]["generationConfig"]["responseMimeType"],
                             "application/json")
            for bad in (self.response(text="not json"), self.response(model="other"),
                        self.response(finish="MAX_TOKENS"), {"candidates": []},
                        self.response(parts=[{"functionCall": {"name": "tool"}}])):
                transport.return_value = bad
                with self.assertRaises(ProviderError) as error:
                    await adapter.generate(self.route, call, credential=self.secret)
                self.assertIs(error.exception.problem, ProviderProblem.INVALID_RESPONSE)
            with self.assertRaises(ProviderError):
                await adapter.generate(self.route, call, credential="bad\nheader")

    async def test_structured_brain_schema_is_opt_in_and_keeps_existing_payload(self):
        from jarvis.provider import ModelClass
        from jarvis.wire import brain_output_schema

        call = replace(self.call, output=OutputMode.JSON, task_class=ModelClass.BRAIN)
        transport = AsyncMock(return_value=self.response(text='{"ok":true}'))
        with patch("jarvis.gemini_adapter.post_json", transport):
            await GeminiAdapter().generate(self.route, call, credential=self.secret)
            baseline = transport.await_args.args[1]
            adapter = GeminiAdapter(strict_brain_schema=True)
            await adapter.generate(self.route, call, credential=self.secret)
            structured = transport.await_args.args[1]
            self.assertEqual(structured["generationConfig"].pop("responseJsonSchema"),
                             brain_output_schema())
            self.assertEqual(structured, baseline)
            with self.assertRaises(ProviderError) as error:
                await adapter.generate(self.route, self.call, credential=self.secret)
            self.assertIs(error.exception.problem, ProviderProblem.CLASS_UNSUPPORTED)
            self.assertEqual(transport.await_count, 2)

    async def test_gemini_reported_usage_keeps_thoughts_separate(self):
        response = self.response()
        response["usageMetadata"] = {"promptTokenCount": 10, "candidatesTokenCount": 7,
                                     "thoughtsTokenCount": 20, "totalTokenCount": 37}
        with patch("jarvis.gemini_adapter.post_json", new_callable=AsyncMock) as transport:
            transport.return_value = response
            reply = await GeminiAdapter().generate(self.route, self.call, credential=self.secret)
            self.assertEqual(reply.usage.fields(), {"input_tokens": 10, "output_tokens": 7,
                "total_tokens": 37, "reasoning_tokens": 20})
            response.pop("usageMetadata")
            reply = await GeminiAdapter().generate(self.route, self.call, credential=self.secret)
            self.assertTrue(all(value is None for value in reply.usage.fields().values()))
