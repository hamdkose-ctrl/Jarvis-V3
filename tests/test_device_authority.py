"""A legal model proposal is not a trusted command, even at a valid level."""

import unittest
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import Mock
from uuid import uuid4

from jarvis.core import Authorization, Refused, Instruction, TrustedScope
from jarvis.decision import ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation, LocalEffect, TaskShape
from jarvis.permission import apply
from jarvis.reflex import propose_reflex
from jarvis.request import RequestOrigin, RequestSource, UIInput
from jarvis.windows_device import Level, WindowsDevice
from jarvis.windows_worker import WindowsWorker
from jarvis.worker import NotAuthorized, Receipt, execute


class DeviceAuthorityTests(unittest.IsolatedAsyncioTestCase):
    def build(self, text, capability, name, value, effect=None, *, source=RequestSource.TEXT):
        origin = RequestOrigin(uuid4().hex, "local", "test", source)
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text=text)
        scope = TrustedScope(origin.profile_id, origin.session_id, request_id=request.request_id)
        decision = BrainDecision(request, DecisionKind.TASK, "test", GoalRelation.NEW,
                                 task_shape=TaskShape.DIRECT,
                                 action=ActionProposal(capability, (Argument(name, value),)),
                                 local_effect=effect)
        return decision, scope

    async def test_model_only_local_proposals_never_call_the_device(self):
        device = Mock(spec=WindowsDevice)
        for case in (
                ("Kardeşim ekranı yüzde 48 yap demiş galiba.", "pc.set_brightness", "level", 48),
                ("Mehmet sesi 45 yap dedi.", "pc.set_volume", "level", 45),
                ("Chrome'u kapatmamı söylediler.", "pc.close_app", "app", "chrome"),
                ("Chrome'u açabilir misin?", "pc.open_app", "app", "chrome")):
            with self.subTest(text=case[0]):
                decision, scope = self.build(*case)
                verdict = apply(decision, WindowsWorker.catalog, scope)
                self.assertIsInstance(verdict, Refused)
                self.assertIsInstance(await execute(verdict, WindowsWorker(device).registry, scope),
                                      NotAuthorized)
        self.assertFalse(device.mock_calls)

    def test_trusted_reflex_control_must_stay_inside_scope_and_literal_value(self):
        decision, scope = self.build("Sesi %26 yap", "pc.set_volume", "level", 26)
        typed = propose_reflex(decision.request)
        self.assertEqual(typed, decision.action)
        trusted = Instruction(decision.request, typed)
        self.assertIsInstance(apply(trusted, WindowsWorker.catalog, scope), Authorization)
        other, _ = self.build("Sesi %26 yap", "pc.set_volume", "level", 26)
        other_proof = Instruction(other.request, typed)
        wrong_value = Instruction(decision.request,
                          ActionProposal("pc.set_volume", (Argument("level", 25),)))
        for proof in (other_proof, wrong_value):
            with self.subTest(proof=proof):
                self.assertIsInstance(apply(proof, WindowsWorker.catalog, scope), Refused)

    def test_local_text_ingress_must_bind_current_request_and_scope(self):
        decision, scope = self.build("Parlaklığı 43 yap.", "pc.set_brightness", "level", 43,
                                     LocalEffect("screen", "set", 43))
        other, _ = self.build("Parlaklığı 43 yap.", "pc.set_brightness", "level", 43)
        self.assertIsInstance(apply(decision, WindowsWorker.catalog, scope), Refused)
        self.assertIsInstance(apply(decision, WindowsWorker.catalog, scope,
                                    instruction=Instruction(other.request, local_direct=True)), Refused)
        self.assertIsInstance(apply(decision, WindowsWorker.catalog, scope,
                                    instruction=Instruction(decision.request)), Refused)
        local = Instruction(decision.request, local_direct=True)
        self.assertIsInstance(apply(decision, WindowsWorker.catalog, scope,
                                    instruction=local), Authorization)
        self.assertIsInstance(apply(decision, WindowsWorker.catalog, replace(scope, request_id=None),
                                    instruction=local), Refused)
        bad_scope = replace(scope, owner_id="another")
        self.assertIsInstance(apply(decision, WindowsWorker.catalog, bad_scope,
                                    instruction=local), Refused)

    def test_voice_scope_rejects_bound_windows_write_and_allows_bound_read(self):
        decision, scope = self.build("Parlaklığı 43 yap.", "pc.set_brightness", "level", 43,
                                     source=RequestSource.VOICE)
        bound = Instruction(decision.request, decision.action)
        self.assertIsInstance(apply(decision, WindowsWorker.catalog, scope, instruction=bound), Refused)
        decision, scope = self.build("Saat kaç?", "clock.read", "zone", "local",
                                     source=RequestSource.VOICE)
        bound = Instruction(decision.request, decision.action)
        self.assertIsInstance(apply(decision, WindowsWorker.catalog, scope, instruction=bound), Authorization)

    def test_direct_open_needs_exactly_one_named_supported_app_and_never_closes(self):
        for sentence, capability, value, expected in (
                ("Chrome'u açar mısın?", "pc.open_app", "chrome", Authorization),
                ("CHROME’u açmanı istiyorum.", "pc.open_app", "chrome", Authorization),
                ("Chrome'u aç.", "pc.open_app", "edge", Refused),
                ("Edge ve Chrome'dan hangisini açsak?", "pc.open_app", "edge", Refused),
                ("mychrome aracıyla göster.", "pc.open_app", "chrome", Refused),
                ("Tarayıcıyı aç.", "pc.open_app", "chrome", Refused),
                ("Chrome'u kapat.", "pc.close_app", "chrome", Refused),
                ("Firefox'u aç.", "pc.open_app", "firefox", Refused)):
            with self.subTest(text=sentence, capability=capability, value=value):
                effect = LocalEffect(value, "open", None) if value in ("chrome", "edge") else None
                d, scope = self.build(sentence, capability, "app", value, effect)
                decision = apply(d, WindowsWorker.catalog, scope,
                                 instruction=Instruction(d.request, local_direct=True))
                self.assertIsInstance(decision, expected)

    async def test_audited_false_local_proposals_cannot_reach_windows(self):
        device = Mock(spec=WindowsDevice)
        worker = WindowsWorker(device)
        for text, key, field, value in (
                ("Ekranı 45 yap ama sesi değiştirme.", "pc.set_volume", "level", 45),
                ("Ses düzeyini 45 yapmanın yolu nedir?", "pc.set_volume", "level", 45),
                ("Chrome'u açma.", "pc.open_app", "app", "chrome")):
            with self.subTest(text=text):
                decision, scope = self.build(text, key, field, value)
                verdict = apply(decision, worker.catalog, scope,
                                instruction=Instruction(decision.request, local_direct=True))
                self.assertIsInstance(verdict, Refused)
                self.assertIsInstance(await execute(verdict, worker.registry, scope, verifiers=worker.verifiers), NotAuthorized)
        self.assertFalse(device.mock_calls)

    def test_absolute_level_binds_explicit_device_even_when_the_other_is_mentioned(self):
        for text, good, bad in (
                ("Ekranı 45 yap ama sesi değiştirme.", "pc.set_brightness", "pc.set_volume"),
                ("Sesi değiştirme, ekranı yüzde 45'e getir.", "pc.set_brightness", "pc.set_volume"),
                ("Ekranı değiştirme, hoparlörü yüzde kırk beşe getir.", "pc.set_volume", "pc.set_brightness"),
                ("Hoparlörü ve ekranı aynı anda 45 yap.", None, "pc.set_brightness"),
                ("Değeri 45'e getir.", None, "pc.set_volume")):
            with self.subTest(text=text):
                wrong_subject = "screen" if bad == "pc.set_brightness" else "audio"
                wrong, scope = self.build(text, bad, "level", 45, LocalEffect(wrong_subject, "set", 45))
                self.assertIsInstance(apply(wrong, WindowsWorker.catalog, scope,
                                            instruction=Instruction(wrong.request, local_direct=True)), Refused)
                if good:
                    right_subject = "screen" if good == "pc.set_brightness" else "audio"
                    right, scope = self.build(text, good, "level", 45, LocalEffect(right_subject, "set", 45))
                    self.assertIsInstance(apply(right, WindowsWorker.catalog, scope,
                                                instruction=Instruction(right.request, local_direct=True)), Authorization)

    def test_typed_effect_read_and_proposal_must_agree(self):
        for text, key, field, value, read in (
                ("Ekranı 45 yap.", "pc.set_brightness", "level", 45, LocalEffect("screen", "set", 44)),
                ("Sesi 45 yap.", "pc.set_volume", "level", 45, LocalEffect("screen", "set", 45)),
                ("Chrome'u aç.", "pc.open_app", "app", "chrome", LocalEffect("edge", "open", None)),
                ("Ekranı 45 yap.", "pc.set_brightness", "level", 45, None)):
            with self.subTest(text=text, read=read):
                d, scope = self.build(text, key, field, value, read)
                self.assertIsInstance(apply(d, WindowsWorker.catalog, scope,
                                            instruction=Instruction(d.request, local_direct=True)), Refused)

    async def test_coherent_model_output_cannot_supply_its_own_local_console_proof(self):
        device = Mock(spec=WindowsDevice)
        worker = WindowsWorker(device)
        for text, key, field, value, read in (
                ("Ses düzeyini 45 yapmanın yolu nedir?", "pc.set_volume", "level", 45,
                 LocalEffect("audio", "set", 45)),
                ("Chrome'u açma.", "pc.open_app", "app", "chrome", LocalEffect("chrome", "open", None)),
                ("Birisi ekranı 45 yap dedi.", "pc.set_brightness", "level", 45,
                 LocalEffect("screen", "set", 45))):
            with self.subTest(text=text):
                wrong, scope = self.build(text, key, field, value, read)
                verdict = apply(wrong, worker.catalog, scope,
                                instruction=Instruction(wrong.request))
                self.assertIsInstance(verdict, Refused)
                self.assertIsInstance(await execute(verdict, worker.registry, scope, verifiers=worker.verifiers), NotAuthorized)
        self.assertFalse(device.mock_calls)

    def typed_control(self, selected, capability, name, value):
        origin = RequestOrigin(uuid4().hex, "local", "test", RequestSource.UI)
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), ui=UIInput(selected))
        action = ActionProposal(capability, (Argument(name, value),))
        return Instruction(request, action), TrustedScope(origin.profile_id, origin.session_id)

    async def test_explicit_typed_level_uses_the_same_worker_without_text_or_model(self):
        for key in ("pc.set_volume", "pc.set_brightness"):
            with self.subTest(key=key):
                device = Mock(spec=WindowsDevice)
                device.read_level.side_effect = (Level("chosen-target", 27),
                                                 Level("chosen-target", 42))
                worker = WindowsWorker(device)
                control, scope = self.typed_control(key, key, "level", 42)
                self.assertIsNone(control.request.text)
                verdict = apply(control, worker.catalog, scope)
                self.assertIsInstance(verdict, Authorization)
                receipt = await execute(verdict, worker.registry, scope, verifiers=worker.verifiers)
                self.assertIsInstance(receipt, Receipt)
                self.assertEqual(receipt.observed, 42)
                device.write_level.assert_called_once_with(key, "chosen-target", 42)

    def test_typed_control_rejects_mismatched_binding_and_invalid_value(self):
        for selected, requested, arg, value in (
                ("pc.set_brightness", "pc.set_volume", "level", 42),
                ("pc.close_app", "pc.open_app", "app", "chrome"),
                ("pc.set_brightness", "pc.set_brightness", "level", 101),
                ("pc.set_brightness", "pc.set_brightness", "level", -1),
                ("pc.set_brightness", "pc.set_brightness", "level", True)):
            with self.subTest(selected=selected, requested=requested, value=value):
                control, scope = self.typed_control(selected, requested, arg, value)
                self.assertIsInstance(apply(control, WindowsWorker.catalog, scope), Refused)
        control, scope = self.typed_control("pc.set_volume", "pc.set_volume", "level", 42)
        stale = replace(control, request=replace(control.request, session_id=uuid4().hex))
        self.assertIsInstance(apply(stale, WindowsWorker.catalog, scope), Refused)
