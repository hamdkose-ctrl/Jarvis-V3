"""A legal model proposal is not a trusted command, even at a valid level."""

import unittest
from datetime import datetime, timezone
from unittest.mock import Mock
from uuid import uuid4

from jarvis.core import Authorization, Refused, TrustedLocalControl, TrustedScope
from jarvis.decision import ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation, TaskShape
from jarvis.permission import apply
from jarvis.reflex import propose_reflex
from jarvis.request import RequestOrigin, RequestSource
from jarvis.windows_device import WindowsDevice
from jarvis.windows_worker import WindowsWorker
from jarvis.worker import NotAuthorized, execute


class DeviceAuthorityTests(unittest.IsolatedAsyncioTestCase):
    def build(self, text, capability, name, value):
        origin = RequestOrigin(uuid4().hex, "local", "test", RequestSource.TEXT)
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text=text)
        scope = TrustedScope(origin.profile_id, origin.session_id)
        decision = BrainDecision(request, DecisionKind.TASK, "test", GoalRelation.NEW,
                                 task_shape=TaskShape.DIRECT,
                                 action=ActionProposal(capability, (Argument(name, value),)))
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

    def test_trusted_reflex_control_must_bind_original_request_and_exact_value(self):
        decision, scope = self.build("Sesi %26 yap", "pc.set_volume", "level", 26)
        typed = propose_reflex(decision.request)
        self.assertEqual(typed, decision.action)
        trusted = TrustedLocalControl(decision.request, typed)
        self.assertIsInstance(apply(decision, WindowsWorker.catalog, scope, trusted_control=trusted),
                              Authorization)

        other, _ = self.build("Sesi %26 yap", "pc.set_volume", "level", 26)
        other_proof = TrustedLocalControl(other.request, typed)
        wrong_target = TrustedLocalControl(decision.request,
                           ActionProposal("pc.set_brightness", (Argument("level", 26),)))
        wrong_value = TrustedLocalControl(decision.request,
                          ActionProposal("pc.set_volume", (Argument("level", 25),)))
        for proof in (other_proof, wrong_target, wrong_value):
            with self.subTest(proof=proof):
                self.assertIsInstance(apply(decision, WindowsWorker.catalog, scope,
                                            trusted_control=proof), Refused)
