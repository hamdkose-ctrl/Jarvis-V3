"""Three user turns, one real Core/GoalCore, controlled provider and Windows device."""
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from unittest.mock import Mock, patch
from uuid import uuid4

from jarvis.__main__ import text_session
from jarvis.brain import BrainTurn, system_prompt
from jarvis.decision import ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation, LocalEffect, TaskShape
from jarvis.paths import ProfilePaths
from jarvis.providers.provider import ModelAccess, ModelRoute
from jarvis.windows_device import Level


class MultiturnLevelTests(unittest.TestCase):
    def run_turns(self, *, final="%35", include_unrelated=False, same_capability=True,
                  repeat=False, stale=False, cancel=False, allow=True, screen=False, check_prompt=False):
        desktop = Mock()
        device_name = "Ekran." if screen else "Ses"
        value = 42 if screen else 35
        texts = ["Bir cihaz\u0131n seviyesini de\u011fi\u015ftirmek istiyorum.", device_name]
        if include_unrelated:
            texts.append("Bana bir c\u00fcmle yaz.")
        if cancel:
            texts.append("Iptal")
        texts.append(final)
        requests, seen = [], []
        def configure(origin, *_):
            requests.extend(origin.create(uuid4().hex, datetime.now(timezone.utc), text=text)
                            for text in texts)
        desktop.configure.side_effect = configure
        desktop.requests.side_effect = lambda: iter(requests + (requests[-1:] if repeat else []))
        desktop.local_effect_allowed.return_value = True

        async def decide(_hub, _profile, context, _catalog, **_):
            request = context.request
            card = next(iter(context.goal_cards), None)
            ref = (card.reference,) if card else ()
            contract=dict(domain_id="pc", expert_id="pc", task_shape=TaskShape.DIRECT)
            if check_prompt and card is not None:
                hint = system_prompt(_catalog, context, allow_level_slots=True)
                if request.text == device_name:
                    self.assertIn('"literal_device":"ekran"', hint)
                    self.assertNotIn('"literal_level":', hint)
                elif request.text == final:
                    self.assertIn('"literal_level":42', hint)
                    self.assertIn('"operation":"set","value":42', hint)
                else:
                    self.assertNotIn('"literal_device":', hint)
                    self.assertNotIn('"literal_level":', hint)
            if request.text == texts[0]:
                decision=BrainDecision(request, DecisionKind.TASK, "Cihaz seviyesini ayarla",
                                       GoalRelation.NEW, missing_fields=("level_device","level"), **contract)
            elif request.text == device_name:
                decision=BrainDecision(request, DecisionKind.TASK, "Ses seviyesini ayarla",
                                       GoalRelation.CONTINUE, references=ref, missing_fields=("level",), **contract)
            elif request.text == "Iptal":
                decision=BrainDecision(request, DecisionKind.TASK, "Bekleyen istegi iptal et",
                                       GoalRelation.CANCEL, references=ref, **contract)
            elif request.text != final:
                decision=BrainDecision(request, DecisionKind.CHAT, "Metin yaz", reply="Bir cumle.")
            else:
                if stale:
                    ref = seen[1]
                cap,target=("pc.set_brightness","screen") if screen or not same_capability else ("pc.set_volume","audio")
                decision=BrainDecision(request, DecisionKind.TASK, "Seviyeyi 35 yap",
                    GoalRelation.CONTINUE if ref else GoalRelation.NEW, references=ref,
                    action=ActionProposal(cap,(Argument("level",value),)),local_effect=LocalEffect(target,"set",value),**contract)
            seen.append(ref)
            return BrainTurn(decision, 0, "gemini", "gemini-3.5-flash-lite")

        with tempfile.TemporaryDirectory() as tmp, patch("jarvis.__main__.WindowsDevice") as device, \
                patch("jarvis.__main__.brain_decide", decide), redirect_stdout(io.StringIO()):
            fixture=device.return_value
            fixture.read_level.side_effect=[Level("test-device",20),Level("test-device",value)]
            fixture.write_level.return_value=True
            self.assertEqual(text_session(ProfilePaths(Path(tmp)/"fixture"), perf_counter(), hub=object(),
                desktop=desktop, route=ModelRoute("gemini","gemini-3.5-flash-lite",ModelAccess.FREE_REMOTE),
                allow_direct_model=allow),0)
            return fixture.write_level.call_args_list, seen

    def test_three_turns_bind_device_and_level_once(self):
        calls, refs=self.run_turns()
        self.assertEqual([call.args for call in calls],[("pc.set_volume","test-device",35)])
        self.assertTrue(refs[1] and refs[2])
        self.assertNotEqual(refs[1],refs[2])

    def test_intervening_chat_does_not_consume_the_goal(self):
        calls, _=self.run_turns(include_unrelated=True)
        self.assertEqual([call.args for call in calls],[("pc.set_volume","test-device",35)])

    def test_spelled_percentage_after_unrelated_chat_for_screen(self):
        calls, _ = self.run_turns(final="Y\u00fczde k\u0131rk iki.", include_unrelated=True,
                                  screen=True, check_prompt=True)
        self.assertEqual([call.args for call in calls], [("pc.set_brightness", "test-device", 42)])

    def test_mismatched_model_target_and_negated_amount_do_not_dispatch(self):
        for options in (dict(same_capability=False),dict(final="%35 olmasin")):
            with self.subTest(options=options):
                self.assertEqual(self.run_turns(**options)[0],[])


    def test_replayed_final_request_cannot_repeat_the_effect(self):
        calls, _ = self.run_turns(repeat=True)
        self.assertEqual([call.args for call in calls], [("pc.set_volume", "test-device", 35)])

    def test_stale_cancelled_and_default_routes_leave_device_unchanged(self):
        for options in (dict(stale=True), dict(cancel=True), dict(allow=False)):
            with self.subTest(options=options):
                self.assertEqual(self.run_turns(**options)[0], [])
