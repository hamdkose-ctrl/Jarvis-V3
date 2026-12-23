"""Local-only semantic comparison stays an evidence-bound suggestion."""
import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from uuid import uuid4

from jarvis.paths import ProfilePaths
from jarvis.providers.provider import ModelAccess, ModelClass, ModelReply, ModelRoute, ProviderBinding, ProviderHub
from jarvis.request import RequestOrigin, RequestSource
from jarvis.web.research_meaning import propose_meaning


class ResearchMeaningTests(IsolatedAsyncioTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.profile = ProfilePaths(Path(temp.name) / "profile")
        origin = RequestOrigin(uuid4().hex, "local", "profile", RequestSource.TEXT)
        self.request = origin.create(uuid4().hex, datetime.now(timezone.utc), text="Compare two reports.")
        self.urls = ("https://example.com/a", "https://example.org/b")
        self.quotes = ("The bridge remained open at noon on Friday.",
                       "On Friday at noon, no traffic could cross the closed bridge.")
        self.rows = [dict(url=u, status="observed", quote=q, dates=[]) for u, q in zip(self.urls, self.quotes)]
        self.route = ModelRoute("test-local", "fixture", ModelAccess.LOCAL)
        self.calls = []

    def hub(self, reply, route=None, classes=(ModelClass.RESEARCH,)):
        calls = self.calls
        class Adapter:
            async def generate(self, route, call, *, credential):
                calls.append((route, call, credential))
                return ModelReply(route.model_id, reply)
        return ProviderHub((ProviderBinding(route or self.route, Adapter(), classes),))

    def reply(self, *, verdict="possible_conflict", quotes=None):
        return json.dumps({"verdict": verdict, "quotes": self.quotes if quotes is None else quotes})

    async def compare(self, hub, route=None):
        return await propose_meaning(hub, self.profile, self.request, route=route or self.route,
                                     topic="bridge", observed=json.dumps(self.rows), urls=self.urls)

    async def test_one_local_research_call_can_propose_conflict(self):
        self.assertEqual(await self.compare(self.hub(self.reply())), "possible_conflict")
        self.assertEqual(len(self.calls), 1)
        route, call, credential = self.calls[0]
        self.assertEqual(route.access, ModelAccess.LOCAL)
        self.assertEqual(call.task_class, ModelClass.RESEARCH)
        self.assertIsNone(credential)
        self.assertEqual(json.loads(call.messages[1].text)["sources"], list(self.quotes))

    async def test_unsupported_remote_missing_and_mismatched_dates_never_call_a_model(self):
        remote = ModelRoute(self.route.provider_id, self.route.model_id, ModelAccess.FREE_REMOTE)
        self.assertIsNone(await self.compare(self.hub(self.reply(), remote), remote))
        self.assertIsNone(await self.compare(self.hub(self.reply(), remote)))
        self.assertIsNone(await self.compare(self.hub(self.reply(), classes=(ModelClass.BRAIN,))))
        self.rows[0]["dates"] = [["event", "2026-12-11"]]
        self.rows[1]["dates"] = [["event", "2026-12-12"]]
        self.assertIsNone(await self.compare(self.hub(self.reply())))
        self.rows[1] = {"url": self.urls[1], "status": "unreadable"}
        self.assertIsNone(await self.compare(self.hub(self.reply())))
        self.assertFalse(self.calls)

    async def test_free_output_wrong_evidence_and_action_instructions_are_rejected(self):
        for reply in (self.reply(quotes=["invented", self.quotes[1]]),
                      self.reply(quotes=self.quotes[::-1]), self.reply(verdict="certain"),
                      '{"verdict":"possible_conflict","quotes":[],"action":"open"}',
                      '{"verdict":"possible_conflict","verdict":"unknown","quotes":[]}',
                      self.reply(verdict="unknown", quotes=[])):
            with self.subTest(reply=reply):
                self.assertIsNone(await self.compare(self.hub(reply)))
