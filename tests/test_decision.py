"""Validate shared proposal data without pretending to have a model or Worker."""

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timezone
import json
import unittest
from uuid import uuid4

from jarvis.decision import (
    ActionProposal, Argument, BrainDecision, DecisionKind, ExpertProposal,
    GoalRelation, TaskShape,
)
from jarvis.request import ContextReference, Request, RequestSource, UIInput
from jarvis.capability import CapabilityHub
from jarvis.wire import decode_brain_decision, encode_message


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.ref = ContextReference("file", "opaque-private-reference")
        self.request = Request(
            request_id=uuid4().hex, session_id=uuid4().hex, owner_id="local",
            profile_id="default", source=RequestSource.TEXT,
            created_at=datetime.now(timezone.utc), text="Seçtiğim belgeyi aç",
            context=(self.ref,),
        )
        self.action = ActionProposal("files.open", (Argument("target", self.ref),))

    def direct(self, **changes):
        values = dict(request=self.request, kind=DecisionKind.TASK,
                      intent="open_file", relation=GoalRelation.NEW,
                      domain_id="files", task_shape=TaskShape.DIRECT,
                      references=(self.ref,), action=self.action)
        values.update(changes)
        return BrainDecision(**values)

    def test_brain_and_expert_share_request_and_action_without_effect(self):
        brain = self.direct()
        expert = ExpertProposal(brain.request, "files", brain.action,
                                evidence=brain.references, step_hint="open selected file")
        self.assertIs(brain.request, self.request)
        self.assertIs(expert.request, self.request)
        self.assertIs(expert.action, brain.action)
        self.assertEqual(expert.evidence, self.request.context)
        self.assertNotIn(self.request.text, repr(brain))
        self.assertNotIn(self.ref.reference_id, repr(expert))
        for proposal in (brain, expert, self.action):
            for name in ("authorized", "executed", "effect", "result"):
                self.assertFalse(hasattr(proposal, name))
        with self.assertRaises(FrozenInstanceError):
            brain.action = None

    def test_conversation_clarification_and_direct_task_boundaries(self):
        for kind in DecisionKind:
            if kind.is_task:
                continue
            decision = BrainDecision(self.request, kind, "describe", reply="Anladım.")
            self.assertIsNone(decision.action)
            self.assertEqual(decision.reply, "Anladım.")
            with self.assertRaises(ValueError):
                self.direct(kind=kind)
            # The one voice: a conversational decision without text is not a decision.
            with self.assertRaises(ValueError):
                BrainDecision(self.request, kind, "describe")
            with self.assertRaises(ValueError):
                BrainDecision(self.request, kind, "describe", reply="   ")
        with self.assertRaises(ValueError):
            BrainDecision(self.request, DecisionKind.CHAT, "describe", reply="x" * 4001)
        unresolved = self.direct(action=None, relation=None, task_shape=None,
                                 missing_fields=("target",))
        self.assertIsNone(unresolved.action)
        for changes in (
                {"missing_fields": ("target",)}, {"relation": None},
                {"task_shape": None}, {"task_shape": TaskShape.BATCH},
                {"task_shape": TaskShape.LONG}, {"task_shape": TaskShape.SCHEDULED},
                {"relation": GoalRelation.CANCEL}, {"relation": GoalRelation.PAUSE},
                {"relation": GoalRelation.RESUME}, {"kind": "task"},
                {"intent": ""}, {"references": ("invented",)},
                {"missing_fields": ("target", "target")},
                {"action": "files.open"}, {"expert_id": 12}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.direct(**changes)
        typed = replace(self.request, source=RequestSource.UI, text=None, ui=UIInput("open"))
        with self.assertRaises(ValueError):
            self.direct(request=typed)
        self.assertIs(ExpertProposal(typed, "files", self.action).request, typed)

    def test_unresolved_task_cannot_carry_local_effect(self):
        from jarvis.decision import LocalEffect
        valid = self.direct(action=None, local_effect=LocalEffect("audio", "set", 30))
        for changes in ({"missing_fields": ("target",)}, {"relation": GoalRelation.CANCEL},
                        {"relation": GoalRelation.PAUSE}, {"relation": GoalRelation.RESUME}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "resolved operation"):
                replace(valid, **changes)

    def test_communication_kind_cannot_become_immediate_effect_or_goal_control(self):
        for kind in (DecisionKind.REPORT, DecisionKind.PROHIBITION, DecisionKind.METHOD, DecisionKind.EXAMPLE):
            for changes in ({"task_shape": TaskShape.DIRECT},
                            {"relation": GoalRelation.CANCEL},
                            {"references": (ContextReference("goal", "observed"),)}):
                with self.subTest(kind=kind, changes=changes), self.assertRaises(ValueError):
                    BrainDecision(self.request, kind, "describe", reply="Anladım.", **changes)
        # All conversational kinds obey the same no-task-shape rule.
        # Plain replies may continue reading a source or describe a goal.
        for kind in (DecisionKind.CHAT, DecisionKind.EXPLANATION, DecisionKind.AUDIT):
            valid = BrainDecision(self.request, kind, "describe", reply="Anladım.",
                                  relation=GoalRelation.CONTINUE, references=(self.ref,))
            self.assertEqual(decode_brain_decision(encode_message(valid), request=self.request,
                                                   hub=CapabilityHub()), valid)
            goal_ref = ContextReference("goal", "observed")
            audit_view = replace(valid, relation=GoalRelation.NEW, references=(goal_ref,))
            self.assertEqual(decode_brain_decision(encode_message(audit_view), request=self.request,
                hub=CapabilityHub(), available_references=(goal_ref,)), audit_view)
            for field, value in (
                    *(("task_shape", shape) for shape in TaskShape),
                    *(("relation", relation) for relation in GoalRelation
                      if relation not in (GoalRelation.NEW, GoalRelation.CONTINUE))):
                with self.subTest(kind=kind, field=field, value=value):
                    with self.assertRaises(ValueError):
                        replace(valid, **{field: value})
                    raw = json.loads(encode_message(valid))
                    raw["payload"][field] = value.value
                    with self.assertRaises(ValueError):
                        decode_brain_decision(json.dumps(raw), request=self.request,
                                              hub=CapabilityHub())
        deferred = BrainDecision(self.request, DecisionKind.CONDITIONAL_TASK, "later",
                                 GoalRelation.NEW, task_shape=TaskShape.SCHEDULED)
        self.assertIs(deferred.kind.family, DecisionKind.TASK)
        # The live decoder, rather than a retired provider schema, owns this boundary.
        for kind in DecisionKind:
            if kind is DecisionKind.CONDITIONAL_TASK:
                decision = deferred
            elif kind is DecisionKind.TASK:
                # An empty catalog cannot supply a domain. Preserve task intent
                # without inventing a registered expert or executable action.
                decision = self.direct(action=None, domain_id=None)
            else:
                decision = BrainDecision(self.request, kind, "describe", reply="Anladım.")
            raw = json.loads(encode_message(decision))
            self.assertEqual(raw["payload"]["kind"], kind.value)
            self.assertEqual(decode_brain_decision(json.dumps(raw), request=self.request,
                                                   hub=CapabilityHub()), decision)
        raw["payload"]["kind"] = "unknown_communication_kind"
        with self.assertRaises(ValueError):
            decode_brain_decision(json.dumps(raw), request=self.request, hub=CapabilityHub())
        # Missing capability is not an invalid intent; inventing a catalog
        # domain or expert is invalid even when no execution is proposed.
        unavailable = self.direct(action=None, domain_id=None)
        self.assertEqual(decode_brain_decision(encode_message(unavailable), request=self.request,
                                               hub=CapabilityHub()), unavailable)
        for changes in ({"domain_id": "files"}, {"expert_id": "files"}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "unknown domain or expert"):
                decode_brain_decision(encode_message(replace(unavailable, **changes)),
                                      request=self.request, hub=CapabilityHub())
        self.assertIsNone(deferred.action)
        for changes in ({"task_shape": TaskShape.DIRECT},
                        {"action": self.action},
                        {"relation": GoalRelation.RESUME},
                        {"references": (ContextReference("goal", "observed"),)}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(deferred, **changes)

    def test_brain_nested_records_roundtrip(self):
        from jarvis.decision import LocalEffect, MemoryTarget
        decisions = (
            BrainDecision(self.request, DecisionKind.TASK, "Ses ayarı",
                          GoalRelation.NEW, task_shape=TaskShape.DIRECT,
                          local_effect=LocalEffect("audio", "set", 30)),
            BrainDecision(self.request, DecisionKind.CHAT, "Kayıt sorusu",
                          GoalRelation.NEW, reply="Kayıt aranıyor.",
                          memory_question=True, memory_target=MemoryTarget("adres", "adres")),
        )
        for decision in decisions:
            with self.subTest(kind=decision.kind):
                self.assertEqual(decode_brain_decision(encode_message(decision),
                    request=self.request, hub=CapabilityHub()), decision)

    def test_argument_shape_is_shared_and_fails_closed(self):
        for value in ("text", 1, 1.5, True, None, self.ref):
            arg = Argument("value", value)
            self.assertIs(arg.value, value)
        for value in ([], {}, object(), float("nan"), float("inf")):
            with self.subTest(value=repr(value)), self.assertRaises(ValueError):
                Argument("value", value)
        with self.assertRaises(ValueError):
            Argument("", 1)
        for args in ([], ("value",), (Argument("x", 1), Argument("x", 2))):
            with self.subTest(args=args), self.assertRaises(ValueError):
                ActionProposal("files.open", args)
        with self.assertRaises(ValueError):
            ActionProposal("")
        with self.assertRaises(ValueError):
            ExpertProposal(self.request, "", self.action)
        with self.assertRaises(ValueError):
            ExpertProposal(self.request, "files", self.action, evidence=("fake",))
