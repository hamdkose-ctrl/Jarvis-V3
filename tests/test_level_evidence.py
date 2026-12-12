"""06.3: a level proposed by the model must match the user's literal value."""

import unittest
from datetime import datetime, timezone
from unittest.mock import Mock
from uuid import uuid4

from jarvis.core import Authorization, Refused, TrustedLocalControl, TrustedScope
from jarvis.decision import ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation, TaskShape
from jarvis.permission import apply
from jarvis.request import RequestOrigin, RequestSource
from jarvis.windows_device import WindowsDevice
from jarvis.windows_worker import WindowsWorker
from jarvis.worker import NotAuthorized, execute


class LevelEvidenceTests(unittest.IsolatedAsyncioTestCase):
    def decision(self, text, proposed, capability="pc.set_volume"):
        origin = RequestOrigin(uuid4().hex, "local", "test", RequestSource.TEXT)
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text=text)
        scope = TrustedScope(origin.profile_id, origin.session_id)
        action = ActionProposal(capability, (Argument("level", proposed),))
        decision = BrainDecision(request, DecisionKind.TASK, "test", GoalRelation.NEW,
                                 task_shape=TaskShape.DIRECT, action=action)
        verdict = apply(decision, WindowsWorker.catalog, scope,
                        trusted_control=TrustedLocalControl(request, action))
        return verdict, scope

    async def test_signed_decimal_ambiguous_or_quoted_levels_never_reach_worker(self):
        cases = (
            ("Sesi biraz kıs", 26),
            ("Sesi 26,5 yap", 26),
            ("Sesi -26 yap", 26),
            ("Sesi-26 yap", 26),
            ("Sesi ,26 yap", 26),
            ("Sesi 2.6e1 yap", 2),
            ("Sesi 25 yapma; yirmi altıya indir", 25),
            ("Sesi 26 ya da 25 yap", 26),
            ("Sesi yüzde yirmi altı, ekranı 45 yap", 26),
            ("Bana ‘Sesi %26 yap’ dediler", 26),
            ("Dün 'Sesi %26 yap' demiştim", 26),
            ("Sesi yüzde yirmi altı yedi yap", 26),
            ("Sesi 101 yap", 101),
        )
        device = Mock(spec=WindowsDevice)
        for text, proposed in cases:
            with self.subTest(text=text):
                verdict, scope = self.decision(text, proposed)
                self.assertIsInstance(verdict, Refused)
                result = await execute(verdict, WindowsWorker(device).registry, scope)
                self.assertIsInstance(result, NotAuthorized)
        self.assertFalse(device.mock_calls)

    def test_live_counterexample_rejects_25_and_accepts_explicit_26(self):
        text = "Sesi biraz değil tam yüzde yirmi altıya indirir misin?"
        wrong, _ = self.decision(text, 25)
        right, _ = self.decision(text, 26)
        self.assertIsInstance(wrong, Refused)
        self.assertIsInstance(right, Authorization)

    def test_unique_literal_levels_keep_the_existing_text_flows(self):
        for text, level, capability in (
            ("Sesi %26 yap", 26, "pc.set_volume"),
            ("SESi YÜZDE 0 yap", 0, "pc.set_volume"),
            ("Ekranı 45 yap ama sesi değiştirme.", 45, "pc.set_brightness"),
            ("Ekranı %45'e indir", 45, "pc.set_brightness"),
            ("Parlaklığı yüzde kırk beşe indir", 45, "pc.set_brightness"),
            ("Parlaklığı yüzde yüze çıkar", 100, "pc.set_brightness"),
        ):
            with self.subTest(text=text):
                verdict, _ = self.decision(text, level, capability)
                self.assertIsInstance(verdict, Authorization)
