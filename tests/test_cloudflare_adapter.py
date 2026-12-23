"""Cloudflare Free explicit route tests; no live account required."""

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from jarvis.providers.cloudflare_adapter import CloudflareAdapter
from jarvis.credentials import ProfileSecrets
from jarvis.paths import ProfilePaths
from jarvis.providers.provider import (
    MessageRole, ModelCall, ModelClass, ModelMessage, OutputMode, ProviderError, ProviderProblem,
)
from jarvis.providers.provider_catalog import provider_hub
from jarvis.request import RequestOrigin, RequestSource


class CloudflareAdapterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.hub = provider_hub()
        self.route = next(route for route in self.hub.routes() if route.provider_id == "cloudflare")
        origin = RequestOrigin(uuid4().hex, "local", "default", RequestSource.TEXT)
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text="Türkçe deneme")
        self.call = ModelCall(request, (ModelMessage(MessageRole.USER, request.text),))
        self.account = "a" * 32
        self.token = "synthetic-cloudflare-token"
        self.credential = self.account + ":" + self.token

    def response(self, *, text="Merhaba", model=None, finish="stop"):
        return {"model": self.route.model_id if model is None else model,
                "choices": [{"finish_reason": finish,
                             "message": {"role": "assistant", "content": text}}]}

    async def test_cloudflare_explicit_route_and_own_account(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = ProfilePaths(Path(directory) / "default")
            secrets = ProfileSecrets(profile)
            secrets.write("groq", "different-provider-key")
            transport = AsyncMock(return_value=self.response())
            with patch("jarvis.providers.cloudflare_adapter.post_json", transport):
                kwargs = dict(profile=profile, provider_id="cloudflare", model_id=self.route.model_id)
                with self.assertRaises(ProviderError) as error:
                    await self.hub.generate(self.call, **kwargs)
                self.assertIs(error.exception.problem, ProviderProblem.CREDENTIAL_MISSING)
                transport.assert_not_awaited()
                secrets.write("cloudflare", self.credential)
                reply = await self.hub.generate(self.call, **kwargs)
                self.assertEqual(reply.provider_id, "cloudflare")
                self.assertEqual(reply.text, "Merhaba")
                url, payload = transport.await_args.args
                self.assertEqual(url, f"https://api.cloudflare.com/client/v4/accounts/{self.account}/ai/v1/chat/completions")
                self.assertEqual(transport.await_args.kwargs["credential"], self.token)
                self.assertEqual(payload["model"], self.route.model_id)
                self.assertEqual(payload["max_tokens"], 2048)
                self.assertNotIn("gateway", payload)
                self.assertEqual(self.hub.alternatives_for(self.route), ())
                self.assertEqual(self.hub.route_for(ModelClass.CODE).provider_id, "groq")
                self.assertEqual(self.hub.route_for(ModelClass.CODE, provider_id="cloudflare",
                    model_id=self.route.model_id), self.route)

    async def test_cloudflare_json_and_reject_invalid_account_or_reply(self):
        adapter = CloudflareAdapter()
        call = replace(self.call, output=OutputMode.JSON)
        transport = AsyncMock(return_value=self.response(text='{"ok":true}'))
        with patch("jarvis.providers.cloudflare_adapter.post_json", transport):
            for credential in ("bad", "../evil:" + self.token, self.account + ":bad\nheader"):
                with self.assertRaises(ProviderError):
                    await adapter.generate(self.route, call, credential=credential)
            transport.assert_not_awaited()
            reply = await adapter.generate(self.route, call, credential=self.credential)
            self.assertEqual(reply.text, '{"ok":true}')
            self.assertEqual(transport.await_args.args[1]["response_format"], {"type": "json_object"})
            for bad in (self.response(text="not json"), self.response(model="wrong"),
                        self.response(finish="length"), {"success": False}):
                transport.return_value = bad
                with self.assertRaises(ProviderError) as error:
                    await adapter.generate(self.route, call, credential=self.credential)
                self.assertIs(error.exception.problem, ProviderProblem.INVALID_RESPONSE)
