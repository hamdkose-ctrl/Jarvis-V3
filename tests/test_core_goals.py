"""08: real SQLite state, scope, version fencing and common Brain context."""

import asyncio
from contextlib import closing, redirect_stdout
import io
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from uuid import uuid4

from jarvis.brain import BrainTurn, system_prompt
from jarvis.capability import ArgumentSpec, Capability, CapabilityHub, EffectKind, Support, ValueKind
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.context import build_context
from jarvis.core import TrustedScope
from jarvis.core_goals import GoalCore, GoalConflict, GoalStorageError, describe_resolution
from jarvis.decision import ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation, TaskShape
from jarvis.memory import Memory
from jarvis.paths import ProfilePaths
from jarvis.permission import apply
from jarvis.provider import ModelAccess
from jarvis.request import ContextReference, RequestOrigin, RequestSource, UIInput
from jarvis.runtime import GoalLifecycle
from jarvis.wire import decode_brain_decision, encode_message
from jarvis.worker import Receipt, WorkerResult, execute


class GoalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.profile = ProfilePaths(Path(tmp.name) / "p")
        self.core = GoalCore(self.profile)
        self.origin = RequestOrigin(uuid4().hex, "local", "p", RequestSource.TEXT)
        self.conv = uuid4().hex

    def request(self, text="Araştırma hazırlayalım", *, origin=None):
        return (origin or self.origin).create(uuid4().hex, datetime.now(timezone.utc), text=text)

    def decision(self, request, relation=GoalRelation.NEW, *, intent="Araştırma",
                 refs=(), missing=(), shape=TaskShape.LONG):
        return BrainDecision(request, DecisionKind.TASK, intent, relation,
                             task_shape=shape, references=refs, missing_fields=missing)

    def create(self, intent="Araştırma"):
        request = self.request(intent)
        result = self.core.resolve(self.decision(request, intent=intent), self.conv,
                                   origin=self.origin, cards=())
        self.assertIsNotNone(result.state)
        return result.state

    def propose(self, card, relation, *, origin=None, text="Bunu düzenle"):
        origin = origin or replace(self.origin, available_references=(card.reference,))
        request = self.request(text, origin=origin)
        decision = self.decision(request, relation, refs=(card.reference,), intent=text,
                                 shape=TaskShape.DIRECT)
        return self.core.resolve(decision, self.conv, origin=origin, cards=(card,))

    def test_two_goals_reopen_and_independent_control(self):
        first = self.create("Piyasa özeti")
        second = self.create("Dosya inceleme")
        self.assertNotEqual(first.identity, second.identity)
        self.core = GoalCore(self.profile)
        request = self.request()
        self.assertEqual({c.identity for c in self.core.cards(self.conv, request, origin=self.origin)},
                         {first.identity, second.identity})
        paused = self.propose(first.card, GoalRelation.PAUSE).state
        self.assertEqual(paused.lifecycle, GoalLifecycle.PAUSED)
        self.assertEqual(paused.version, first.version + 1)
        resumed = self.propose(paused.card, GoalRelation.RESUME).state
        revised = self.propose(resumed.card, GoalRelation.CHANGE, text="Haftalık piyasa özeti").state
        self.assertEqual(revised.plan_version, first.plan_version + 1)
        self.assertEqual(revised.intent, "Haftalık piyasa özeti")
        added = self.propose(revised.card, GoalRelation.ADD, text="Kur verisini de ekle").state
        self.assertIn("Kur verisini", added.intent)
        self.assertEqual(added.plan_version, revised.plan_version + 1)
        cancelled = self.propose(added.card, GoalRelation.CANCEL).state
        self.assertEqual(cancelled.lifecycle, GoalLifecycle.CANCELLED)
        self.assertEqual(self.core.read(second.identity.goal_id, self.conv, request,
                                        origin=self.origin), second)
        self.assertEqual(self.propose(cancelled.card, GoalRelation.RESUME).feedback.reason,
                         "terminal_goal")

    def test_no_last_goal_guess_and_feedback_bound_to_request(self):
        first, second = self.create("A"), self.create("B")
        cards = (first.card, second.card)
        origin = replace(self.origin, available_references=tuple(c.reference for c in cards))
        request = self.request("Onu durdur", origin=origin)
        decision = self.decision(request, GoalRelation.CANCEL, shape=TaskShape.DIRECT)
        result = self.core.resolve(decision, self.conv, origin=origin, cards=cards)
        self.assertEqual(result.feedback.request_id, request.request_id)
        self.assertEqual(result.feedback.reason, "goal_selection_required")
        self.assertEqual(describe_resolution(result), "Hangi hedefi kastediyorsun?")
        self.assertEqual(self.core.read(first.identity.goal_id, self.conv, request, origin=origin), first)
        self.assertEqual(self.core.read(second.identity.goal_id, self.conv, request, origin=origin), second)

    def test_wrong_owner_and_other_conversation_rejected(self):
        goal = self.create()
        foreign = replace(self.origin, owner_id="foreign")
        with self.assertRaises(ValueError):
            self.core.read(goal.identity.goal_id, self.conv, self.request(origin=foreign), origin=foreign)
        with self.assertRaises(GoalConflict):
            self.core.read(goal.identity.goal_id, uuid4().hex, self.request(), origin=self.origin)
        foreign_profile = ProfilePaths(self.profile.root.parent / "q")
        other = GoalCore(foreign_profile)
        with self.assertRaises(ValueError):
            other.cards(self.conv, self.request(), origin=self.origin)
        self.assertFalse((foreign_profile.data_dir / "goals.sqlite3").exists())

    def test_stale_cas_and_cancel_fence(self):
        goal = self.create()
        request = self.request()
        self.assertEqual(self.core.assert_runnable(goal.card, request, origin=self.origin), goal)
        changed = self.propose(goal.card, GoalRelation.CHANGE).state
        self.assertEqual(self.propose(goal.card, GoalRelation.CANCEL).feedback.reason, "stale_goal")
        with self.assertRaises(GoalConflict):
            self.core.assert_runnable(goal.card, request, origin=self.origin)
        cancelled = self.propose(changed.card, GoalRelation.CANCEL).state
        for card in (changed.card, cancelled.card):
            with self.assertRaises(GoalConflict):
                self.core.assert_runnable(card, request, origin=self.origin)

    def test_concurrent_mutations_have_one_winner_and_no_lost_update(self):
        goal = self.create()
        barrier = threading.Barrier(2)
        origin = replace(self.origin, available_references=(goal.card.reference,))
        def attempt(relation):
            core = GoalCore(self.profile)
            request = self.request(origin=origin)
            decision = self.decision(request, relation, refs=(goal.card.reference,),
                                     shape=TaskShape.DIRECT)
            barrier.wait(timeout=5)
            return core.resolve(decision, self.conv, origin=origin, cards=(goal.card,))
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(attempt, relation) for relation in
                    (GoalRelation.CANCEL, GoalRelation.CHANGE)]
            results = [job.result(timeout=10) for job in jobs]
        self.assertEqual(sum(r.state is not None for r in results), 1)
        self.assertEqual(sum(r.feedback is not None and r.feedback.reason == "stale_goal"
                             for r in results), 1)
        current = self.core.read(goal.identity.goal_id, self.conv, self.request(), origin=self.origin)
        self.assertEqual(current.version, goal.version + 1)

    def test_duplicate_request_never_creates_or_mutates_twice(self):
        request = self.request()
        decision = self.decision(request)
        first = self.core.resolve(decision, self.conv, origin=self.origin, cards=())
        replay = self.core.resolve(decision, self.conv, origin=self.origin, cards=())
        self.assertEqual(replay.feedback.reason, "duplicate_request")
        self.assertEqual(len(self.core.cards(self.conv, self.request(), origin=self.origin)), 1)
        self.assertIsNotNone(first.state)

    def test_corrupt_and_foreign_store_fail_closed(self):
        goal = self.create()
        path = self.profile.data_dir / "goals.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE goals SET state=? WHERE id=?", ('{"broken":true}', goal.identity.goal_id))
        with self.assertRaises(GoalStorageError):
            self.core.cards(self.conv, self.request(), origin=self.origin)
        with closing(sqlite3.connect(path)) as db, db:
            self.assertEqual(db.execute("SELECT state FROM goals").fetchone()[0], '{"broken":true}')
            db.execute("PRAGMA user_version=99")
        with self.assertRaises(GoalStorageError):
            self.core.cards(self.conv, self.request(), origin=self.origin)
        with closing(sqlite3.connect(path)) as db, db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 99)

    def test_typed_ui_controls_use_same_reducer(self):
        goal = self.create()
        origin = RequestOrigin(uuid4().hex, "local", "p", RequestSource.UI, (goal.card.reference,))
        request = origin.create(uuid4().hex, datetime.now(timezone.utc),
                                ui=UIInput("goal.pause"), context=(goal.card.reference,))
        paused = self.core.control(request, goal.card, GoalRelation.PAUSE,
                                   origin=origin, conversation_id=self.conv)
        self.assertEqual(paused.state.lifecycle, GoalLifecycle.PAUSED)
        with self.assertRaises(ValueError):
            self.core.control(request, goal.card, GoalRelation.CANCEL,
                              origin=origin, conversation_id=self.conv)

    def test_goal_context_wire_and_source_question_remain_separate(self):
        memory = Memory(self.profile)
        now = datetime.now(timezone.utc)
        self.conv = memory.create_conversation(now)
        goal = self.create("Belge araştır")
        old = self.request("Hangi belge?")
        memory.record_request(self.conv, old, origin=self.origin)
        memory.ask(self.conv, old.request_id, reference_kind="last_output", asked_at=now)
        origin = replace(self.origin, available_references=(goal.card.reference,))
        request = self.request("Araştırmayı durdur", origin=origin)
        memory.record_request(self.conv, request, origin=origin)
        context = build_context(memory, self.conv, request, origin=origin, goal_cards=(goal.card,))
        self.assertEqual(context.goal_references, (goal.card.reference,))
        self.assertEqual(context.available_references, ())
        self.assertIsNotNone(context.open_question)
        catalog = Catalog(CapabilityHub())
        prompt = system_prompt(catalog, context)
        self.assertIn(goal.card.reference.reference_id, prompt)
        self.assertIn("Belge araştır", prompt)
        proposal = self.decision(request, GoalRelation.CANCEL, refs=context.goal_references,
                                 shape=TaskShape.DIRECT)
        raw = encode_message(proposal)
        with self.assertRaises(ValueError):
            decode_brain_decision(raw, request=request, hub=catalog.hub)
        decoded = decode_brain_decision(raw, request=request, hub=catalog.hub,
                                        available_references=context.goal_references)
        result = self.core.resolve(decoded, self.conv, origin=origin, cards=context.goal_cards)
        self.assertEqual(result.state.lifecycle, GoalLifecycle.CANCELLED)
        self.assertEqual(memory.open_question(self.conv).request_id, old.request_id)
        with self.assertRaises(ValueError):
            build_context(memory, self.conv, request, origin=self.origin, goal_cards=(goal.card,))

    def test_short_receipt_records_actual_file_observation_only_once(self):
        path = self.profile.root.parent / "record.txt"
        path.write_text("observed", encoding="utf-8")
        capability = Capability("record.read", "records", "records", "Read",
                                Support.SUPPORTED, (), ValueKind.TEXT, EffectKind.READ_ONLY)
        catalog = Catalog(CapabilityHub((capability,)),
                          (CatalogEntry("record.read", "Record", "Read a local test record"),))
        request = self.request("Kaydı oku")
        decision = replace(self.decision(request, shape=TaskShape.DIRECT),
                           action=ActionProposal("record.read"))
        scope = TrustedScope("p", request.session_id)
        class Reader:
            async def run(self, auth):
                return WorkerResult(auth.capability.capability_id, auth.request.request_id,
                                    auth.proposal.arguments, path.read_text(encoding="utf-8"))
        receipt = asyncio.run(execute(apply(decision, catalog, scope),
                                      {"record.read": Reader()}, scope))
        self.assertIsInstance(receipt, Receipt)
        self.assertFalse(self.core.resolve(decision, self.conv, origin=self.origin, cards=()).handled)
        with self.assertRaises(ValueError):
            self.core.record_direct(decision, self.conv, origin=self.origin)
        result = self.core.record_direct(receipt, self.conv, origin=self.origin)
        self.assertEqual(result.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual(result.result_value, path.read_text(encoding="utf-8"))
        history = GoalCore(self.profile).execution_records(result.identity.goal_id, self.conv,
                                                           request, origin=self.origin)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].observed, result.result_value)
        self.assertEqual(history[0].evidence, result.result_reference)
        self.assertEqual(history[0].status.value, "accepted")
        self.assertEqual(result.progress.completed, 1)
        self.assertEqual(GoalCore(self.profile).read(result.identity.goal_id, self.conv, self.request(),
                                                    origin=self.origin), result)
        with self.assertRaises(GoalConflict):
            self.core.record_direct(receipt, self.conv, origin=self.origin)

    def test_experience_requires_real_core_receipt_and_explicit_feedback(self):
        memory = Memory(self.profile)
        conversation = memory.create_conversation(datetime.now(timezone.utc))
        path = self.profile.root.parent / "experience.txt"
        path.write_text("synthetic observed", encoding="utf-8")
        capability = Capability("record.read", "records", "records", "Read",
                                Support.SUPPORTED, (), ValueKind.TEXT, EffectKind.READ_ONLY)
        catalog = Catalog(CapabilityHub((capability,)),
                          (CatalogEntry("record.read", "Record", "Read a local test record"),))
        request = self.request("Kaydı oku")
        memory.record_request(conversation, request, origin=self.origin)
        decision = replace(self.decision(request, shape=TaskShape.DIRECT),
                           action=ActionProposal("record.read"))
        scope = TrustedScope("p", request.session_id)

        class Reader:
            async def run(self, auth):
                return WorkerResult(auth.capability.capability_id, auth.request.request_id,
                                    auth.proposal.arguments, path.read_text(encoding="utf-8"))

        receipt = asyncio.run(execute(apply(decision, catalog, scope),
                                      {"record.read": Reader()}, scope))
        self.assertIsInstance(receipt, Receipt)
        goal = self.core.record_direct(receipt, conversation, origin=self.origin)
        feedback = self.request("kayıt okuma yararlı")
        args = dict(conversation_id=conversation, goal_id=goal.identity.goal_id,
                    attempt_id=request.request_id, request=feedback,
                    origin=self.origin, useful=True, feedback=feedback.text)
        with self.assertRaises(ValueError):
            memory.record_experience(**{**args, "attempt_id": uuid4().hex})
        with self.assertRaises(ValueError):
            memory.record_experience(**{**args, "feedback": "model suggestion"})
        with self.assertRaises(ValueError):
            Memory(ProfilePaths(self.profile.root.parent / "foreign")).record_experience(**args)
        experience = memory.record_experience(**args)
        self.assertEqual(Memory(self.profile).experiences(), (experience,))
        self.assertEqual(experience.execution_request_id, request.request_id)
        self.assertNotIn("yararlı", repr(experience))
        self.assertEqual(self.core.read(goal.identity.goal_id, conversation, feedback,
                                        origin=self.origin), goal)
        with self.assertRaises(ValueError):
            memory.record_experience(**args)
        correction = self.request("kayıt okuma yetersiz")
        corrected = memory.record_experience(**{**args, "request": correction,
            "feedback": correction.text, "useful": False, "expected_version": experience.version})
        self.assertGreater(corrected.version, experience.version)
        self.assertFalse(corrected.useful)
        self.assertFalse(memory.delete_experience(request.request_id, expected_version=experience.version))
        new_conv = memory.create_conversation(datetime.now(timezone.utc))
        current = self.request("kayıt okuma")
        memory.record_request(new_conv, current, origin=self.origin)
        self.assertEqual(memory.recall(new_conv, current)[2], (corrected,))
        self.assertTrue(memory.forget_conversation(conversation))
        self.assertEqual(memory.experiences(), ())
        self.assertEqual(memory.recall(new_conv, current)[2], ())
        self.assertEqual(self.core.read(goal.identity.goal_id, conversation, feedback,
                                        origin=self.origin), goal)
        with self.assertRaises(ValueError):
            memory.record_experience(**args)

    def test_explicit_goal_selection_cannot_be_overridden_by_model(self):
        first, second = self.create("Bir"), self.create("İki")
        origin = replace(self.origin, available_references=(first.card.reference, second.card.reference))
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text="Bunu durdur",
                                context=(first.card.reference,))
        proposal = self.decision(request, GoalRelation.CANCEL, refs=(second.card.reference,),
                                 shape=TaskShape.DIRECT)
        result = self.core.resolve(proposal, self.conv, origin=origin, cards=(first.card, second.card))
        self.assertEqual(result.feedback.reason, "goal_selection_required")
        self.assertEqual(self.core.read(first.identity.goal_id, self.conv, request, origin=origin), first)
        self.assertEqual(self.core.read(second.identity.goal_id, self.conv, request, origin=origin), second)

    def test_goal_reference_cannot_be_used_as_domain_resource(self):
        goal = self.create()
        ref = goal.card.reference
        capability = Capability("record.read", "records", "records", "Read",
                                Support.SUPPORTED, (ArgumentSpec("target", ValueKind.REFERENCE),),
                                ValueKind.TEXT, EffectKind.READ_ONLY)
        hub = CapabilityHub((capability,))
        request = self.request()
        decision = replace(self.decision(request, shape=TaskShape.DIRECT),
                           action=ActionProposal("record.read", (Argument("target", ref),)))
        with self.assertRaises(ValueError):
            decode_brain_decision(encode_message(decision), request=request, hub=hub,
                                  available_references=(ref,))

    def test_current_text_ingress_uses_one_decision_per_turn_and_keeps_two_goals(self):
        from jarvis.__main__ import text_session
        calls = []
        async def decide(_hub, _profile, context, _catalog, **kwargs):
            calls.append(context)
            request = context.request
            if len(calls) <= 2:
                decision = self.decision(request, intent=("Piyasa" if len(calls) == 1 else "Dosya"))
            elif len(calls) == 3:
                first = next(card for card in context.goal_cards if card.intent == "Piyasa")
                decision = self.decision(request, GoalRelation.PAUSE, refs=(first.reference,),
                                         shape=TaskShape.DIRECT)
            else:
                decision = BrainDecision(request, DecisionKind.CHAT, "Sohbet",
                                         reply="Merhaba.")
            return BrainTurn(decision, 100, "test", "test")
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO("Piyasayı araştır\nDosyayı incele\nPiyasa işini beklet\nMerhaba\n")), \
                patch("jarvis.__main__.brain_decide", decide), redirect_stdout(output):
            code = text_session(self.profile, perf_counter(), hub=object(),
                                route=SimpleNamespace(provider_id="test", model_id="test", access=ModelAccess.LOCAL))
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 4)
        conv = Memory(self.profile).conversations()[0]
        cards = self.core.cards(conv, self.request(), origin=self.origin)
        self.assertEqual({card.intent: card.lifecycle for card in cards},
                         {"Piyasa": GoalLifecycle.PAUSED, "Dosya": GoalLifecycle.CREATED})
        self.assertIn("duraklatıldı", output.getvalue())
        self.assertIn("Merhaba", output.getvalue())
