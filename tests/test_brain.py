"""04.1 - one semantic Brain: bounded prompt in, strict decision out, no effect."""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from jarvis.brain import (BrainContractError, MAX_HISTORY, decide, system_prompt,
                          task_preview)
from jarvis.candidates import Candidate, CandidateKind, CandidateSnapshot
from jarvis.capability import (ArgumentSpec, Capability, CapabilityHub, EffectKind, Support,
                               ValueKind)
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.context import build_context
from jarvis.decision import DecisionKind
from jarvis.memory import Memory
from jarvis.paths import ProfilePaths
from jarvis.provider import (ModelAccess, ModelClass, ModelReply, ModelRoute, OutputMode,
                             ProviderBinding, ProviderError, ProviderHub, ProviderProblem)
from jarvis.request import RequestOrigin, RequestSource


def capability():
    return Capability(
        "files.open", "files", "files", "Dosya aç", Support.SUPPORTED,
        (ArgumentSpec("target", ValueKind.TEXT, required=True),),
        ValueKind.TEXT, EffectKind.READ_ONLY,
    )


class FakeAdapter:
    """Test-only model double; returns whatever answer the case pins."""

    def __init__(self):
        self.answer = ""
        self.calls = []

    async def generate(self, route, call, *, credential):
        self.calls.append((route, call, credential))
        return ModelReply(route.model_id, self.answer)


class BrainCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.profile = ProfilePaths(Path(self.directory.name) / "profile-a")
        self.hub = CapabilityHub((capability(),))
        self.catalog = Catalog(self.hub, (CatalogEntry("files.open", "Dosya aç",
                                                       "Seçili dosyayı açar."),))
        self.memory = Memory(self.profile)
        self.origin = RequestOrigin(uuid4().hex, "local", self.profile.root.name, RequestSource.TEXT)
        self.conversation = self.memory.create_conversation(datetime.now(timezone.utc))
        self.route = ModelRoute("local", "model", ModelAccess.LOCAL)
        self.adapter = FakeAdapter()
        self.providers = ProviderHub((ProviderBinding(
            self.route, self.adapter, (ModelClass.BRAIN,)),))

    def ask(self, text, *, candidates=None):
        request = self.origin.create(uuid4().hex, datetime.now(timezone.utc), text=text)
        self.memory.record_request(self.conversation, request, origin=self.origin)
        return build_context(self.memory, self.conversation, request, origin=self.origin,
                             candidates=candidates)


class BrainPromptTests(BrainCase):
    def test_prompt_is_bounded_and_keeps_the_request_out_of_it(self):
        for index in range(12):
            old = self.origin.create(uuid4().hex, datetime.now(timezone.utc),
                                     text="önceki " + str(index) + " " + "x" * 500)
            self.memory.record_request(self.conversation, old, origin=self.origin)
            self.memory.record_reply(self.conversation, old.request_id, "y" * 800,
                                     provider_id="p", model_id="m",
                                     created_at=datetime.now(timezone.utc))
        request = self.origin.create(uuid4().hex, datetime.now(timezone.utc),
                                     text="şimdiki istek metni")
        self.memory.record_request(self.conversation, request, origin=self.origin)
        context = build_context(self.memory, self.conversation, request, origin=self.origin)
        prompt = system_prompt(self.catalog, context)
        self.assertIn("files.open", prompt)
        self.assertNotIn("x" * 300, prompt)
        self.assertNotIn("y" * 300, prompt)
        self.assertNotIn(request.text, prompt)
        self.assertIn("Yalnız tek bir JSON nesnesi", prompt)
        history_lines = [line for line in prompt.splitlines() if line.startswith("- kullanıcı:")]
        self.assertLessEqual(len(history_lines), MAX_HISTORY)

    def test_explicit_preferences_reach_the_brain_prompt(self):
        self.memory.set_preference("hitap", "bana patron diye hitap et",
                                   updated_at=datetime.now(timezone.utc))
        prompt = system_prompt(self.catalog, self.ask("merhaba"))
        self.assertIn("Kullanıcının açık tercihleri:", prompt)
        self.assertIn("hitap: bana patron diye hitap et", prompt)

    def test_candidates_are_shown_as_observation_not_selection(self):
        snapshot = CandidateSnapshot("local", self.profile.root.name, datetime.now(timezone.utc),
                                     (Candidate(CandidateKind.SELECTED_FILE, "f1", "a.txt",
                                                "session-observation"),))
        self.origin = RequestOrigin(self.origin.session_id, "local", self.profile.root.name,
                                    RequestSource.TEXT, snapshot.references())
        prompt = system_prompt(self.catalog, self.ask("onu aç", candidates=snapshot))
        self.assertIn("Gözlenen adaylar", prompt)
        self.assertIn("seçim değil", prompt)
        self.assertNotIn("Seçili referanslar:", prompt)


class BrainDecideTests(BrainCase):
    def decision(self, request, **payload):
        values = {"reply": "Anladım.", "kind": "chat", "intent": "sohbet", "relation": None,
                  "domain_id": None, "expert_id": None, "task_shape": None,
                  "references": [], "missing_fields": [], "action": None}
        values.update(payload)
        return json.dumps({"schema_version": 1, "kind": "brain_decision",
                           "payload": dict(values, request_id=request.request_id)})

    async def call(self, context, answer):
        self.adapter.answer = answer
        return await decide(self.providers, self.profile, context, self.catalog, route=self.route)

    async def test_chat_decision_uses_json_mode_and_returns_only_a_proposal(self):
        context = self.ask("Merhaba, nasılsın?")
        turn = await self.call(context, self.decision(context.request, reply="İyiyim, teşekkürler."))
        self.assertIs(turn.decision.kind, DecisionKind.CHAT)
        self.assertEqual(turn.reply_text, "İyiyim, teşekkürler.")
        self.assertGreater(turn.prompt_chars, 0)
        self.assertIsNone(turn.decision.action)
        route, call, _ = self.adapter.calls[0]
        self.assertIs(call.output, OutputMode.JSON)
        for name in ("authorized", "executed", "effect"):
            self.assertFalse(hasattr(turn.decision, name))

    async def test_unseen_reference_or_expert_is_rejected(self):
        context = self.ask("onu aç")
        with self.assertRaises(ValueError):
            await self.call(context, self.decision(
                context.request, kind="task", reply="Açıyorum.", intent="aç", relation="new",
                expert_id="files", task_shape="direct",
                references=[{"kind": "file", "reference_id": "uydurma"}]))
        with self.assertRaises(ValueError):
            await self.call(context, self.decision(
                context.request, kind="task", reply="Tamam.", intent="yap", relation="new",
                expert_id="olmayan-uzman", task_shape="direct"))

    async def test_plain_text_and_missing_reply_are_contract_failures(self):
        context = self.ask("Merhaba")
        # The model boundary rejects non-JSON before any Brain parsing.
        with self.assertRaises(ProviderError):
            await self.call(context, "Merhaba! Size nasıl yardımcı olabilirim?")
        payload = json.loads(self.decision(context.request))
        payload["payload"].pop("reply")
        with self.assertRaises(ValueError):
            await self.call(context, json.dumps(payload))

    async def test_one_bounded_repair_then_success_uses_the_models_own_text(self):
        context = self.ask("Merhaba")
        calls = []
        answers = ['{"schema_version":1,"kind":"brain_decision","payload":{"kind":"chat"}}',
                   self.decision(context.request, reply="Düzeltildi.")]

        async def generate(route, call, *, credential):
            calls.append(call)
            return ModelReply(route.model_id, answers[min(len(calls), len(answers)) - 1])

        self.adapter.generate = generate
        first = await decide(self.providers, self.profile, context, self.catalog, route=self.route)
        self.assertEqual(first.reply_text, "Düzeltildi.")
        self.assertEqual(len(calls), 2)
        self.assertEqual([item.role.value for item in calls[1].messages],
                         ["system", "user", "assistant", "user"])
        self.assertIn("sözleşmeye uymadı", calls[1].messages[-1].text)

    async def test_repair_is_attempted_once_and_then_waits_instead_of_guessing(self):
        context = self.ask("Merhaba")
        calls = []

        async def generate(route, call, *, credential):
            calls.append(call)
            return ModelReply(route.model_id, '{"schema_version":1,"kind":"brain_decision","payload":{}}')

        self.adapter.generate = generate
        with self.assertRaises(BrainContractError):
            await decide(self.providers, self.profile, context, self.catalog, route=self.route)
        self.assertEqual(len(calls), 2)

    async def test_provider_failure_is_not_repaired(self):
        context = self.ask("Merhaba")
        calls = []

        async def generate(route, call, *, credential):
            calls.append(call)
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)

        self.adapter.generate = generate
        with self.assertRaises(ProviderError):
            await decide(self.providers, self.profile, context, self.catalog, route=self.route)
        self.assertEqual(len(calls), 1)

    async def test_task_preview_names_the_proposal_without_claiming_an_effect(self):
        context = self.ask("a.txt dosyasını aç")
        turn = await self.call(context, self.decision(
            context.request, kind="task", reply="Hazırım.", intent="open", relation="new",
            domain_id="files", expert_id="files", task_shape="direct",
            action={"capability_id": "files.open",
                    "arguments": [{"name": "target", "value": "a.txt"}]}))
        preview = task_preview(turn.decision)
        self.assertIn("Yürütülmedi", preview)
        self.assertIn("files.open", preview)
        self.assertNotIn("açıldı", preview)


class LocalActionReviewTests(BrainCase):
    def setUp(self):
        super().setUp()
        from jarvis.windows_worker import WindowsWorker
        self.catalog = WindowsWorker.catalog

    @staticmethod
    def action(capability, name, value):
        return {"capability_id": capability, "arguments": [{"name": name, "value": value}]}

    async def probe(self, text, proposed, review):
        ctx = self.ask(text)
        first = json.dumps({"schema_version": 1, "kind": "brain_decision", "payload": {
            "kind": "task", "intent": "effect", "relation": "new", "domain_id": None,
            "expert_id": None, "task_shape": "direct", "references": [], "missing_fields": [],
            "reply": "Istek alindi.", "action": proposed}})
        answers = iter((first, review))
        calls = []

        async def generate(route, call, *, credential):
            calls.append(call)
            answer = next(answers)
            if isinstance(answer, ProviderError):
                raise answer
            return ModelReply(route.model_id, answer)

        self.adapter.generate = generate
        turn = await decide(self.providers, self.profile, ctx, self.catalog, route=self.route)
        return turn, calls

    @staticmethod
    def review(action):
        return json.dumps({"schema_version": 1, "kind": "direct_action_check",
                           "payload": {"action": action}})

    async def test_unquoted_report_is_removed_when_second_read_finds_no_current_request(self):
        action = self.action("pc.set_volume", "level", 45)
        original = "Mehmet bana sesi 45 yap dedi, haberin olsun."
        turn, calls = await self.probe(original, action, self.review(None))
        self.assertIsNone(turn.decision.action)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1].request, turn.decision.request)
        self.assertEqual([msg.role.value for msg in calls[1].messages], ["system", "user"])
        self.assertEqual(calls[1].messages[1].text, original)
        self.assertNotIn("Istek alindi.", calls[1].messages[0].text)

    async def test_clear_chrome_request_keeps_the_agreed_action_without_user_question(self):
        action = self.action("pc.open_app", "app", "chrome")
        turn, calls = await self.probe("Chrome'u açabilir misin?", action, self.review(action))
        self.assertEqual(turn.decision.action.capability_id, "pc.open_app")
        self.assertEqual(turn.decision.action.arguments[0].value, "chrome")
        self.assertEqual(len(calls), 2)

    async def test_adjudication_does_not_substitute_wrong_device_or_guess_on_error(self):
        action = self.action("pc.open_app", "app", "chrome")
        for confirmation in (
                self.review(self.action("pc.open_app", "app", "edge")),
                self.review(self.action("pc.close_app", "app", "chrome")),
                '{"schema_version":1,"kind":"direct_action_check","payload":{"action":null,"action":null}}',
                ProviderError(ProviderProblem.RATE_LIMITED)):
            with self.subTest(kind=type(confirmation).__name__):
                turn, calls = await self.probe("Chrome'u aç", action, confirmation)
                self.assertIsNone(turn.decision.action)
                self.assertEqual(len(calls), 2)

    async def test_read_only_does_not_use_review_or_a_second_model_call(self):
        action = self.action("clock.read", "zone", "local")
        turn, calls = await self.probe("Şu anda saat nedir?", action, "")
        self.assertEqual(turn.decision.action.capability_id, "clock.read")
        self.assertEqual(len(calls), 1)
