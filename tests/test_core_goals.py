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
from jarvis.core import Instruction, Receipt, TrustedScope
from jarvis.core_goals import GoalCore, GoalConflict, GoalStorageError, MAX_CARDS, describe_resolution
from jarvis.decision import ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation, TaskShape
from jarvis.memory import Memory
from jarvis.paths import ProfilePaths
from jarvis.permission import apply
from jarvis.provider import ModelAccess
from jarvis.request import ContextReference, RequestOrigin, RequestSource, UIInput
from jarvis.runtime import EffectState, GoalLifecycle, ResultStatus, WorkerResult
from jarvis.wire import decode_brain_decision, encode_message
from jarvis.worker import execute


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

    def test_pending_task_input_reuses_goal_and_rejects_stale_or_cancelled_answers(self):
        initial = self.request("Araştırma için konu eksik")
        result = self.core.resolve(self.decision(initial, missing=("konu",), shape=TaskShape.LONG),
                                    self.conv, origin=self.origin, cards=())
        waiting = result.state
        self.assertIs(waiting.lifecycle, GoalLifecycle.WAITING)
        self.assertEqual(waiting.missing_fields, ("konu",))
        self.assertIsNone(waiting.current_plan)
        self.assertFalse(waiting.steps)
        self.assertIn("Netleştirir misin?", describe_resolution(result))
        self.core = GoalCore(self.profile)
        origin = replace(self.origin, available_references=(waiting.card.reference,))
        unrelated = self.request("Selam", origin=origin)
        self.assertFalse(self.core.resolve(BrainDecision(unrelated, DecisionKind.CHAT, "Sohbet",
            reply="Selam"), self.conv, origin=origin, cards=(waiting.card,)).handled)
        self.assertEqual(self.core.cards(self.conv, unrelated, origin=origin), (waiting.card,))
        answer = self.request("Konu enerji, dönem de eksik", origin=origin)
        partial = self.core.resolve(self.decision(answer, GoalRelation.CONTINUE,
            intent="Enerji araştırması", refs=(waiting.card.reference,), missing=("dönem",)),
            self.conv, origin=origin, cards=(waiting.card,)).state
        self.assertEqual(partial.identity, waiting.identity)
        self.assertEqual(partial.original_request_id, initial.request_id)
        self.assertEqual(partial.missing_fields, ("dönem",))
        stale = self.request("Geçen yıl", origin=origin)
        self.assertEqual(self.core.resolve(self.decision(stale, GoalRelation.CONTINUE,
            refs=(waiting.card.reference,)), self.conv, origin=origin, cards=(waiting.card,)).feedback.reason,
            "stale_goal")
        origin = replace(self.origin, available_references=(partial.card.reference,))
        answer = self.request("2025", origin=origin)
        complete = self.core.resolve(self.decision(answer, GoalRelation.CONTINUE,
            intent="2025 enerji araştırması", refs=(partial.card.reference,)),
            self.conv, origin=origin, cards=(partial.card,)).state
        self.assertEqual(complete.identity, waiting.identity)
        self.assertEqual(complete.original_request_id, initial.request_id)
        self.assertEqual(complete.last_request_id, answer.request_id)
        self.assertIs(complete.lifecycle, GoalLifecycle.CREATED)
        self.assertEqual(complete.missing_fields, ())
        self.assertIsNone(complete.current_plan)
        self.assertEqual(len(self.core.cards(self.conv, self.request(), origin=self.origin)), 1)
        pending = self.core.resolve(self.decision(self.request(), missing=("konu",)),
            self.conv, origin=self.origin, cards=()).state
        cancelled = self.propose(pending.card, GoalRelation.CANCEL).state
        self.assertIs(cancelled.lifecycle, GoalLifecycle.CANCELLED)
        self.assertFalse(cancelled.missing_fields)
        origin = replace(self.origin, available_references=(pending.card.reference,))
        late = self.request("Enerji", origin=origin)
        self.assertEqual(self.core.resolve(self.decision(late, GoalRelation.CONTINUE,
            refs=(pending.card.reference,)), self.conv, origin=origin, cards=(pending.card,)).feedback.reason,
            "stale_goal")

    def test_direct_clarification_requires_fresh_authorization_and_one_claim(self):
        capability = Capability("record.read", "records", "records", "Read", Support.SUPPORTED,
                                (ArgumentSpec("number", ValueKind.INTEGER),), ValueKind.TEXT, EffectKind.READ_ONLY)
        catalog = Catalog(CapabilityHub((capability,)),
                          (CatalogEntry("record.read", "Record", "Read a local test record"),))
        initial = self.request("Kaydı oku, numara eksik")
        waiting = self.core.resolve(self.decision(initial, shape=TaskShape.DIRECT, missing=("number",)),
                                    self.conv, origin=self.origin, cards=()).state
        origin = replace(self.origin, available_references=(waiting.card.reference,))
        answer = self.request("2", origin=origin)
        decision = replace(self.decision(answer, GoalRelation.CONTINUE, shape=TaskShape.DIRECT,
                           refs=(waiting.card.reference,)),
                           action=ActionProposal("record.read", (Argument("number", 2),)))
        self.core = GoalCore(self.profile)
        resolution = self.core.resolve(decision, self.conv, origin=origin, cards=(waiting.card,))
        self.assertFalse(resolution.handled)
        self.assertEqual(resolution.direct_goal, waiting.card)
        scope = TrustedScope(answer.profile_id, answer.session_id, request_id=answer.request_id,
                             available_references=(waiting.card.reference,))
        from jarvis.core import Refused
        self.assertIsInstance(apply(decision, catalog, scope), Refused)
        self.assertEqual(self.core.read(waiting.identity.goal_id, self.conv, answer, origin=origin), waiting)
        auth = apply(decision, catalog, scope, instruction=Instruction(answer, decision.action))
        with self.assertRaisesRegex(GoalConflict, "stale_clarification"):
            self.core.begin_direct(auth, self.conv, origin=origin)
        with self.assertRaisesRegex(GoalConflict, "stale_clarification"):
            self.core.begin_direct(replace(auth, goal_reference=None), self.conv, origin=origin,
                                   pending_goal=resolution.direct_goal)
        bound = self.core.begin_direct(auth, self.conv, origin=origin, pending_goal=resolution.direct_goal)
        self.assertEqual(bound.correlation.goal, waiting.identity)
        self.assertEqual(bound.correlation.request_id, answer.request_id)
        running = self.core.read(waiting.identity.goal_id, self.conv, answer, origin=origin)
        self.assertEqual(running.original_request_id, initial.request_id)
        self.assertEqual(running.last_request_id, answer.request_id)
        self.assertIs(running.lifecycle, GoalLifecycle.RUNNING)
        self.assertFalse(running.missing_fields)
        self.assertTrue(self.core.direct_current(bound, self.conv))
        with self.assertRaisesRegex(GoalConflict, "stale_clarification"):
            self.core.begin_direct(auth, self.conv, origin=origin, pending_goal=waiting.card)
        self.assertEqual(len(self.core.execution_records(waiting.identity.goal_id, self.conv,
                                                         answer, origin=origin)), 1)
        class Reader:
            async def run(self, auth, *, correlation):
                return WorkerResult(correlation, auth.capability.capability_id, ResultStatus.SUCCEEDED,
                    EffectState.NONE, "Kayıt iki", evidence=(ContextReference("test_read", correlation.attempt_id),),
                    arguments=auth.proposal.arguments)
        receipt = asyncio.run(execute(bound, {"record.read": Reader()}, scope,
            revalidate_plan=lambda auth: self.core.direct_current(auth, self.conv),
            verifiers={"record.read": lambda _auth, result: result.value == "Kayıt iki"}))
        self.assertIsInstance(receipt, Receipt)
        finished = self.core.finish_direct(receipt.authorization, self.conv, receipt)
        self.assertEqual(finished.identity, waiting.identity)
        self.assertIs(finished.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual(finished.result_value, "Kayıt iki")
        self.assertEqual(len(self.core.cards(self.conv, self.request(), origin=self.origin)), 1)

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

    def test_communication_kind_never_retargets_live_goal_and_conditional_has_no_plan(self):
        existing = self.create("Mevcut araştırma")
        origin = replace(self.origin, available_references=(existing.card.reference,))
        for kind in (DecisionKind.REPORT, DecisionKind.PROHIBITION, DecisionKind.METHOD, DecisionKind.EXAMPLE):
            request = self.request("Sentetik iletişim", origin=origin)
            decision = BrainDecision(request, kind, "İşlem talebi değil", reply="Anladım.")
            self.assertFalse(self.core.resolve(decision, self.conv, origin=origin,
                                               cards=(existing.card,)).handled)
        request = self.request("Koşul gerçekleşince yeni işi yap", origin=origin)
        decision = BrainDecision(request, DecisionKind.CONDITIONAL_TASK, request.text,
                                 GoalRelation.NEW, task_shape=TaskShape.SCHEDULED)
        deferred = self.core.resolve(decision, self.conv, origin=origin, cards=(existing.card,)).state
        self.assertIsNotNone(deferred)
        self.assertIs(deferred.task_shape, TaskShape.SCHEDULED)
        self.assertIsNone(deferred.current_plan)
        self.assertNotEqual(deferred.identity, existing.identity)
        self.assertEqual(self.core.read(existing.identity.goal_id, self.conv, request, origin=origin), existing)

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

    def verified_read(self, decision, catalog, read, *, source=None):
        request = decision.request
        scope = TrustedScope(request.profile_id, request.session_id, request_id=request.request_id)

        class Reader:
            async def run(self, auth, *, correlation):
                return WorkerResult(
                    correlation, auth.capability.capability_id, ResultStatus.SUCCEEDED,
                    EffectState.NONE, read(),
                    evidence=(ContextReference("test_read", correlation.attempt_id),),
                    arguments=auth.proposal.arguments,
                )

        def verify(_auth, result):
            if source is not None and result.value == read():
                from hashlib import sha256
                from jarvis.core import ArtifactEvidence
                return ArtifactEvidence(result.value, request.owner_id, request.profile_id, request.request_id,
                                        str(source), sha256(source.read_bytes()).hexdigest())
            return (result.value == read() and
                    result.evidence == (ContextReference("test_read", result.correlation.attempt_id),))

        verdict = apply(decision, catalog, scope, instruction=Instruction(request, decision.action))
        verdict = self.core.begin_direct(verdict, self.conv, origin=self.origin)
        receipt = asyncio.run(execute(verdict, {"record.read": Reader()}, scope, revalidate_plan=lambda a: self.core.direct_current(a, self.conv),
                                      verifiers={"record.read": verify}))
        self.assertIsInstance(receipt, Receipt)
        return receipt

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
        receipt = self.verified_read(decision, catalog, lambda: path.read_text(encoding="utf-8"))
        self.assertFalse(self.core.resolve(decision, self.conv, origin=self.origin, cards=()).handled)
        with self.assertRaises(ValueError):
            self.core.begin_direct(decision, self.conv, origin=self.origin)
        result = self.core.finish_direct(receipt.authorization, self.conv, receipt)
        self.assertEqual(result.lifecycle, GoalLifecycle.SUCCEEDED)
        self.assertEqual(result.result_value, path.read_text(encoding="utf-8"))
        history = GoalCore(self.profile).execution_records(result.identity.goal_id, self.conv,
                                                           request, origin=self.origin)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].observed, result.result_value)
        self.assertEqual(history[0].evidence, result.result_reference)
        self.assertEqual(history[0].status.value, "accepted")
        self.assertEqual(result.progress.completed, 1)
        self.assertEqual(result.result_reference, ContextReference("core_receipt", receipt.result.correlation.attempt_id))
        self.assertEqual(result.evidence, (result.result_reference,) + receipt.result.evidence)
        self.assertEqual(result.steps[0].evidence, result.evidence)
        self.assertEqual(GoalCore(self.profile).read(result.identity.goal_id, self.conv, self.request(),
                                                    origin=self.origin), result)
        with self.assertRaises(GoalConflict):
            self.core.finish_direct(receipt.authorization, self.conv, receipt)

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
        self.conv = conversation
        receipt = self.verified_read(decision, catalog, lambda: path.read_text(encoding="utf-8"))
        goal = self.core.finish_direct(receipt.authorization, conversation, receipt)
        attempt = receipt.result.correlation.attempt_id
        feedback = self.request("kayıt okuma yararlı")
        args = dict(conversation_id=conversation, goal_id=goal.identity.goal_id,
                    attempt_id=attempt, request=feedback,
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
        self.assertFalse(memory.delete_experience(attempt, expected_version=experience.version))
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
        from jarvis.plan_model import PlanUnavailable
        calls = []
        async def decide(_hub, _profile, context, _catalog, **kwargs):
            calls.append(context)
            request = context.request
            turn = len(calls)
            if turn <= 2:
                decision = self.decision(request, intent=("Piyasa" if turn == 1 else "Dosya"))
            elif turn == 4:
                decision = BrainDecision(request, DecisionKind.CHAT, "Sohbet", reply="Merhaba.")
            else:
                relation, title, intent = {
                    3: (GoalRelation.CHANGE, "Piyasa", "Yalnızca BIST"),
                    5: (GoalRelation.PAUSE, "Dosya", "Dosya beklesin"),
                    6: (GoalRelation.CANCEL, "Yalnızca BIST", "BIST işini iptal et"),
                }[turn]
                selected = next(card for card in context.goal_cards if card.intent == title)
                decision = self.decision(request, relation, intent=intent, refs=(selected.reference,),
                                         shape=TaskShape.DIRECT)
            return BrainTurn(decision, 100, "test", "test")

        commands = ("Piyasayı araştır\nDosyayı incele\nPiyasa işini BIST ile sınırla\n"
                    "Merhaba\nDosyayı beklet\nBIST işini iptal et\n")
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO(commands)), \
                patch("jarvis.__main__.brain_decide", decide), \
                patch("jarvis.__main__.propose_plan", side_effect=PlanUnavailable("fixture_no_planner")), \
                patch("jarvis.__main__.run_windows_step") as worker, redirect_stdout(output):
            code = text_session(self.profile, perf_counter(), hub=object(),
                                route=SimpleNamespace(provider_id="test", model_id="test", access=ModelAccess.LOCAL))
        self.assertEqual(code, 0)
        worker.assert_not_called()
        self.assertEqual(len(calls), 6)
        self.assertEqual([tuple(sorted(card.intent for card in call.goal_cards)) for call in calls[:3]],
                         [(), ("Piyasa",), ("Dosya", "Piyasa")])
        memory = Memory(self.profile)
        conv = memory.conversations()[0]
        cards = {card.intent: card for card in GoalCore(self.profile).cards(
            conv, self.request(), origin=self.origin)}
        self.assertEqual({title: (card.lifecycle, card.version, card.plan_version)
                          for title, card in cards.items()},
                         {"Yalnızca BIST": (GoalLifecycle.CANCELLED, 3, 2),
                          "Dosya": (GoalLifecycle.PAUSED, 2, 1)})
        self.assertEqual(cards["Yalnızca BIST"].identity,
                         next(c.identity for c in calls[2].goal_cards if c.intent == "Piyasa"))
        self.assertIn("Merhaba", memory.history(conv)[3].reply)
        self.assertIn("duraklatıldı", output.getvalue())
        self.assertIn("iptal edildi", output.getvalue())

    def test_source_identity_survives_restart_and_revision(self):
        first = ContextReference("last_output", uuid4().hex)
        second = ContextReference("last_output", uuid4().hex)
        origin = replace(self.origin, available_references=(first, second))
        request = self.request(origin=origin)
        created = self.core.resolve(self.decision(request, refs=(first,)), self.conv,
                                    origin=origin, cards=()).state
        self.assertEqual(created.source_references, (first,))
        core = GoalCore(self.profile)
        self.assertEqual(core.read(created.identity.goal_id, self.conv, request,
                                   origin=origin).source_references, (first,))
        origin = replace(origin, available_references=(created.card.reference, second))
        request = self.request(origin=origin)
        revised = core.resolve(self.decision(request, GoalRelation.ADD,
                               refs=(created.card.reference, second)), self.conv,
                               origin=origin, cards=(created.card,)).state
        self.assertEqual(revised.source_references, (first, second))
        unknown = ContextReference("last_output", uuid4().hex)
        rejected = core.resolve(self.decision(self.request(origin=origin), refs=(unknown,)),
                                self.conv, origin=origin, cards=())
        self.assertIsNotNone(rejected.feedback)

    def test_target_question_survives_restart_and_only_exact_answer_consumes(self):
        first, second = self.create("Bir"), self.create("İki")
        cards = (first.card, second.card)
        origin = replace(self.origin, available_references=tuple(c.reference for c in cards))
        request = self.request("Onu durdur", origin=origin)
        result = self.core.resolve(self.decision(request, GoalRelation.CANCEL, missing=("goal",)),
                                   self.conv, origin=origin, cards=cards)
        self.assertEqual(result.feedback.reason, "goal_selection_required")
        core = GoalCore(self.profile)
        question = core.questions(self.conv, self.request(), origin=self.origin)[0]
        self.assertEqual(question.request_id, request.request_id)
        self.assertEqual(question.relation, GoalRelation.CANCEL)
        forged_replay = self.decision(request, GoalRelation.CANCEL, refs=(first.card.reference,))
        self.assertEqual(core.resolve(forged_replay, self.conv, origin=origin, cards=cards).feedback.reason,
                         "duplicate_request")
        origin = replace(origin, available_references=origin.available_references + (question.reference,))
        chat = BrainDecision(self.request(origin=origin), DecisionKind.CHAT, "Sohbet", reply="Selam")
        self.assertFalse(core.resolve(chat, self.conv, origin=origin, cards=cards).handled)
        self.assertEqual(core.questions(self.conv, self.request(), origin=self.origin), (question,))
        wrong = self.decision(self.request(origin=origin), GoalRelation.PAUSE,
                              refs=(question.reference, first.card.reference))
        self.assertEqual(core.resolve(wrong, self.conv, origin=origin, cards=cards).feedback.reason,
                         "question_relation_mismatch")
        answer = self.decision(self.request(origin=origin), GoalRelation.CANCEL,
                               refs=(question.reference, second.card.reference))
        cancelled = core.resolve(answer, self.conv, origin=origin, cards=cards).state
        self.assertEqual(cancelled.lifecycle, GoalLifecycle.CANCELLED)
        self.assertEqual(core.questions(self.conv, self.request(), origin=self.origin), ())
        self.assertEqual(core.read(first.identity.goal_id, self.conv, self.request(),
                                   origin=self.origin), first)
        replay = self.decision(self.request(origin=origin), GoalRelation.CANCEL,
                               refs=(question.reference, first.card.reference))
        self.assertEqual(core.resolve(replay, self.conv, origin=origin, cards=cards).feedback.reason,
                         "stale_question")

    def test_large_observation_scans_once_and_decodes_only_final_cards(self):
        goals = [self.create(f"Ortak rapor ZQ{i:03d}") for i in range(MAX_CARDS + 1)]
        target = max(goals, key=lambda goal: goal.identity.goal_id)
        request = self.request(target.intent)
        statements = []
        decoded = []
        from contextlib import contextmanager
        transaction, read_row = self.core._transaction, self.core._row

        @contextmanager
        def traced_transaction(*args, **kwargs):
            with transaction(*args, **kwargs) as db:
                db.set_trace_callback(statements.append)
                yield db

        def traced_row(row):
            decoded.append(row[0])
            return read_row(row)

        with patch.object(self.core, "_transaction", traced_transaction), \
                patch.object(self.core, "_row", traced_row):
            observation = self.core.observe(self.conv, request, origin=self.origin)
        self.assertTrue(observation.more)
        self.assertEqual(observation.cards[0].reference, target.card.reference)
        self.assertEqual(dict(observation.versions),
                         {goal.card.reference: goal.lifecycle for goal in goals})
        reads = [sql for sql in statements if "FROM goals " in sql]
        with self.subTest("one metadata scan and one bounded card fetch"):
            self.assertEqual(len(reads), 2, reads)
        with self.subTest("each delivered card is decoded just once"):
            self.assertCountEqual(decoded, [card.identity.goal_id for card in observation.cards])

    def test_bounded_goal_pages_do_not_hide_remaining_goals(self):
        created = [self.create(str(index)) for index in range(MAX_CARDS + 2)]
        request = self.request()
        first, more = self.core.card_page(self.conv, request, origin=self.origin)
        rest, more_after = self.core.card_page(self.conv, request, origin=self.origin, offset=MAX_CARDS)
        self.assertTrue(more)
        self.assertFalse(more_after)
        self.assertEqual(len(first), MAX_CARDS)
        self.assertEqual({c.identity for c in first + rest}, {g.identity for g in created})
        target = rest[0]
        origin = replace(self.origin, available_references=(target.reference,))
        selected = origin.create(uuid4().hex, datetime.now(timezone.utc), text="Bunu durdur",
                                 context=(target.reference,))
        self.assertIn(target, self.core.cards(self.conv, selected, origin=origin))
        self.assertEqual(self.propose(target, GoalRelation.CANCEL).state.lifecycle,
                         GoalLifecycle.CANCELLED)

    def test_explicit_target_survives_a_full_page_of_literal_matches(self):
        others = tuple(self.create(f"Arşiv {i:02d}") for i in range(MAX_CARDS))
        target = self.create("Seçili takvim")
        phrase = "Şunları listele: " + ", ".join(other.intent for other in others)
        origin = replace(self.origin, available_references=(target.card.reference,))
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text=phrase,
                                context=(target.card.reference,))
        cards, more = self.core.relevant_cards(self.conv, request, origin=origin)
        self.assertTrue(more)
        self.assertEqual(len(cards), MAX_CARDS)
        self.assertIn(target.card, cards)
        observed = replace(origin, available_references=tuple(card.reference for card in cards))
        decision = self.decision(request, GoalRelation.CANCEL, refs=(target.card.reference,))
        result = self.core.resolve(decision, self.conv, origin=observed, cards=cards)
        self.assertEqual(result.state.lifecycle, GoalLifecycle.CANCELLED)
        self.assertEqual(self.core.read(others[0].identity.goal_id, self.conv, request, origin=observed), others[0])

    def test_reference_receipt_roundtrips_as_typed_result(self):
        ref = ContextReference("artifact", uuid4().hex)
        capability = Capability("record.read", "records", "records", "Read",
                                Support.SUPPORTED, (), ValueKind.REFERENCE, EffectKind.READ_ONLY)
        catalog = Catalog(CapabilityHub((capability,)),
                          (CatalogEntry("record.read", "Record", "Read a local record"),))
        request = self.request("Kaydı oku")
        decision = replace(self.decision(request, shape=TaskShape.DIRECT),
                           action=ActionProposal("record.read"))
        path = self.profile.root.parent / "output.txt"
        path.write_text("verified", encoding="utf-8")
        receipt = self.verified_read(decision, catalog, lambda: ref, source=path)
        state = self.core.finish_direct(receipt.authorization, self.conv, receipt)
        self.assertEqual(state.evidence, (state.result_reference,) + receipt.result.evidence + (ref,))
        self.assertEqual(GoalCore(self.profile).read(state.identity.goal_id, self.conv,
                                                    self.request(), origin=self.origin).result_value, ref)

    def test_long_source_answer_creates_goal_only_after_source_validation(self):
        source = ContextReference("last_output", uuid4().hex)
        origin = replace(self.origin, available_references=(source,))
        request = self.request(origin=origin)
        decision = self.decision(request, GoalRelation.CONTINUE, refs=(source,))
        self.assertFalse(self.core.resolve(decision, self.conv, origin=origin, cards=(),
                                          source_selection_valid=False).handled)
        state = self.core.resolve(decision, self.conv, origin=origin, cards=(),
                                  source_selection_valid=True).state
        self.assertEqual(state.source_references, (source,))


    def test_text_ingress_keeps_goal_question_across_restart_and_independent_chat(self):
        from jarvis.__main__ import text_session
        memory = Memory(self.profile)
        self.conv = memory.create_conversation(datetime.now(timezone.utc))
        first, second = self.create("Piyasa"), self.create("Dosya")
        calls = []
        async def decide(_hub, _profile, context, _catalog, **kwargs):
            calls.append(context)
            request = context.request
            if len(calls) == 1:
                prompt = system_prompt(_catalog, context)
                self.assertIn("Hedef görünmese de ilişkiyi koru", prompt)
                self.assertIn('missing_fields=["goal"]', prompt)
                decision = self.decision(request, GoalRelation.CANCEL, missing=("goal",),
                                         shape=TaskShape.DIRECT)
            elif len(calls) == 2:
                self.assertEqual(len(context.goal_questions), 1)
                prompt = system_prompt(_catalog, context)
                self.assertIn(context.goal_questions[0].reference.reference_id, prompt)
                self.assertIn("önceki relation değerini aynen koru", prompt)
                decision = BrainDecision(request, DecisionKind.CHAT, "Sohbet", reply="Selam")
            else:
                question, = context.goal_questions
                decision = self.decision(request, GoalRelation.CANCEL,
                                         refs=(question.reference, second.card.reference),
                                         shape=TaskShape.DIRECT)
            return BrainTurn(decision, 100, "test", "test")
        output = io.StringIO()
        for utterances in ("Onu durdur\n", "Selam\nDosya olanı\n"):
            with patch("sys.stdin", io.StringIO(utterances)), \
                    patch("jarvis.__main__.brain_decide", decide), redirect_stdout(output):
                code = text_session(self.profile, perf_counter(), hub=object(),
                                    route=SimpleNamespace(provider_id="test", model_id="test"),
                                    conversation_id=self.conv)
            self.assertEqual(code, 0)
        self.assertEqual(len(calls), 3)
        self.assertIn("Hangi hedefi", output.getvalue())
        self.assertIn("Selam", output.getvalue())
        self.assertEqual(self.core.questions(self.conv, self.request(), origin=self.origin), ())
        self.assertEqual(self.core.read(first.identity.goal_id, self.conv, self.request(),
                                       origin=self.origin), first)
        self.assertEqual(self.core.read(second.identity.goal_id, self.conv, self.request(),
                                       origin=self.origin).lifecycle, GoalLifecycle.CANCELLED)

    def test_unavailable_goal_store_does_not_close_chat_or_allow_goal_mutation(self):
        from jarvis.__main__ import text_session
        memory = Memory(self.profile)
        self.conv = memory.create_conversation(datetime.now(timezone.utc))
        goal = self.create()
        path = self.profile.data_dir / "goals.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE goals SET state=? WHERE id=?", ("not JSON", goal.identity.goal_id))
        calls = []
        async def decide(_hub, _profile, context, _catalog, **kwargs):
            calls.append(context)
            decision = (self.decision(context.request) if len(calls) == 1 else
                        BrainDecision(context.request, DecisionKind.CHAT, "Sohbet", reply="Selam"))
            return BrainTurn(decision, 100, "test", "test")
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO("Yeni iş\nSelam\n")), \
                patch("jarvis.__main__.brain_decide", decide), redirect_stdout(output):
            code = text_session(self.profile, perf_counter(), hub=object(),
                                route=SimpleNamespace(provider_id="test", model_id="test"),
                                conversation_id=self.conv)
        self.assertEqual(code, 0)
        self.assertIn("Hedef kayıtlarına erişilemiyor", output.getvalue())
        self.assertIn("Selam", output.getvalue())
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT state FROM goals").fetchall(), [("not JSON",)])


    def test_pending_target_question_rejects_new_and_changed_candidates(self):
        first, second = self.create("Bir"), self.create("İki")
        cards = (first.card, second.card)
        origin = replace(self.origin, available_references=tuple(c.reference for c in cards))
        request = self.request("Onu durdur", origin=origin)
        self.core.resolve(self.decision(request, GoalRelation.CANCEL, missing=("goal",)),
                          self.conv, origin=origin, cards=cards)
        question = self.core.questions(self.conv, self.request(), origin=self.origin)[0]
        self.assertEqual(question.candidate_references, tuple(c.reference for c in cards))
        new = self.create("Üç")
        revised = self.propose(first.card, GoalRelation.CHANGE).state
        cards = (revised.card, second.card, new.card)
        origin = replace(self.origin, available_references=tuple(c.reference for c in cards) +
                         (question.reference,))
        for card in (new.card, revised.card):
            answer = self.decision(self.request(origin=origin), GoalRelation.CANCEL,
                                   refs=(question.reference, card.reference))
            result = self.core.resolve(answer, self.conv, origin=origin, cards=cards)
            self.assertEqual(result.feedback.reason, "question_candidate_changed")
        self.assertEqual(self.core.questions(self.conv, self.request(), origin=self.origin), (question,))
        answer = self.decision(self.request(origin=origin), GoalRelation.CANCEL,
                               refs=(question.reference, second.card.reference))
        self.assertEqual(self.core.resolve(answer, self.conv, origin=origin, cards=cards).state.lifecycle,
                         GoalLifecycle.CANCELLED)

    def test_source_answer_with_remaining_input_is_committed_once(self):
        source = ContextReference("last_output", uuid4().hex)
        origin = replace(self.origin, available_references=(source,))
        question = uuid4().hex
        request = self.request("İlk yanıt", origin=origin)
        decision = self.decision(request, GoalRelation.CONTINUE, refs=(source,),
                                 missing=("dil",), shape=TaskShape.DIRECT)
        first = self.core.resolve(decision, self.conv, origin=origin, cards=(), source_question_id=question)
        self.assertIs(first.state.lifecycle, GoalLifecycle.WAITING)
        self.assertEqual(first.state.missing_fields, ("dil",))
        self.assertEqual(first.state.source_references, (source,))
        self.assertEqual(first.source_answered_by, request.request_id)
        core = GoalCore(self.profile)
        retry = self.request("İlk yanıt", origin=origin)
        second = core.resolve(replace(decision, request=retry), self.conv, origin=origin,
                              cards=(), source_question_id=question)
        self.assertEqual(second, first)
        self.assertEqual(core.committed_source_answer(self.conv, question, retry, origin=origin), first)
        self.assertEqual(len(core.cards(self.conv, retry, origin=origin)), 1)

    def test_waiting_goal_pause_resume_retains_gaps_and_blocks_answer_while_paused(self):
        initial = self.request("Araştırma")
        waiting = self.core.resolve(self.decision(initial, missing=("konu",)), self.conv,
                                    origin=self.origin, cards=()).state
        paused = self.propose(waiting.card, GoalRelation.PAUSE).state
        self.assertEqual(paused.lifecycle, GoalLifecycle.PAUSED)
        self.assertEqual(paused.missing_fields, waiting.missing_fields)
        self.assertIsNone(paused.current_plan)
        origin = replace(self.origin, available_references=(paused.card.reference,))
        answer = self.request("Enerji", origin=origin)
        result = self.core.resolve(self.decision(answer, GoalRelation.CONTINUE,
            intent="Enerji araştırması", refs=(paused.card.reference,)),
            self.conv, origin=origin, cards=(paused.card,))
        self.assertEqual(result.feedback.reason, "paused_goal_requires_resume")
        resumed = self.propose(paused.card, GoalRelation.RESUME).state
        self.assertEqual(resumed.identity, waiting.identity)
        self.assertEqual(resumed.lifecycle, GoalLifecycle.WAITING)
        self.assertEqual(resumed.missing_fields, ("konu",))
        self.assertIsNone(resumed.current_plan)
        origin = replace(self.origin, available_references=(resumed.card.reference,))
        answer = self.request("Enerji", origin=origin)
        resolved = self.core.resolve(self.decision(answer, GoalRelation.CONTINUE,
            intent="Enerji araştırması", refs=(resumed.card.reference,)),
            self.conv, origin=origin, cards=(resumed.card,)).state
        self.assertEqual(resolved.identity, waiting.identity)
        self.assertEqual(resolved.lifecycle, GoalLifecycle.CREATED)
        self.assertFalse(resolved.missing_fields)
        self.assertEqual(len(self.core.cards(self.conv, answer, origin=origin)), 1)

    def test_existing_unstarted_goal_parks_missing_input_without_second_goal(self):
        old = self.create("Araştırma")
        origin = replace(self.origin, available_references=(old.card.reference,))
        req = self.request("Araştırmaya dönem ekle", origin=origin)
        decision = self.decision(req, GoalRelation.CHANGE, intent="Dönemli araştırma",
                                 refs=(old.card.reference,), missing=("dönem",))
        waiting = self.core.resolve(decision, self.conv, origin=origin, cards=(old.card,)).state
        self.assertEqual(waiting.identity, old.identity)
        self.assertEqual(waiting.original_request_id, old.original_request_id)
        self.assertIs(waiting.lifecycle, GoalLifecycle.WAITING)
        self.assertEqual(waiting.missing_fields, ("dönem",))
        self.assertGreater(waiting.plan_version, old.plan_version)
        self.assertEqual(len(self.core.cards(self.conv, self.request(), origin=self.origin)), 1)
        fresh_origin = replace(self.origin, available_references=(waiting.card.reference,))
        answer = self.request("2025", origin=fresh_origin)
        completed = self.core.resolve(self.decision(answer, GoalRelation.CONTINUE,
            intent="2025 araştırması", refs=(waiting.card.reference,)), self.conv,
            origin=fresh_origin, cards=(waiting.card,)).state
        self.assertEqual(completed.identity, old.identity)
        self.assertIs(completed.lifecycle, GoalLifecycle.CREATED)
        self.assertFalse(completed.missing_fields)

    def test_source_question_commit_recovery_reuses_original_goal(self):
        source = ContextReference("last_output", uuid4().hex)
        origin = replace(self.origin, available_references=(source,))
        question_id = uuid4().hex
        request = self.request(origin=origin)
        first = self.core.resolve(self.decision(request, GoalRelation.CONTINUE, refs=(source,)),
                                  self.conv, origin=origin, cards=(), source_question_id=question_id)
        self.assertEqual(first.source_answered_by, request.request_id)
        # Crash before Memory closes the question. Retry from a new process/request.
        core = GoalCore(self.profile)
        retry = self.request(origin=origin)
        second = core.resolve(self.decision(retry, GoalRelation.CONTINUE, refs=(source,)),
                              self.conv, origin=origin, cards=(), source_question_id=question_id)
        self.assertEqual(second.state, first.state)
        self.assertEqual(second.source_answered_by, request.request_id)
        self.assertEqual(len(core.cards(self.conv, retry, origin=origin)), 1)

    def test_overflow_text_retrieves_literal_title_without_selecting_for_brain(self):
        for index in range(MAX_CARDS + 2):
            self.create("Görev-" + str(index).zfill(3) + "-başlık")
        first, _ = self.core.card_page(self.conv, self.request(), origin=self.origin)
        rest, _ = self.core.card_page(self.conv, self.request(), origin=self.origin, offset=MAX_CARDS)
        target = rest[0]
        request = self.request(target.intent + " için çalışmayı durdur")
        cards, more = self.core.relevant_cards(self.conv, request, origin=self.origin)
        self.assertTrue(more)
        self.assertIn(target, cards)
        self.assertNotIn(target, first)
        origin = replace(self.origin, available_references=tuple(c.reference for c in cards))
        result = self.core.resolve(self.decision(request, GoalRelation.CANCEL, missing=("goal",)),
                                   self.conv, origin=origin, cards=cards)
        self.assertEqual(result.feedback.reason, "goal_selection_required")
        self.assertEqual(self.core.read(target.identity.goal_id, self.conv, request,
                                       origin=origin).lifecycle, GoalLifecycle.CREATED)




    def test_overflow_distinctive_goal_name_beats_common_words(self):
        from jarvis.__main__ import text_session
        self.conv = Memory(self.profile).create_conversation(datetime.now(timezone.utc))
        for index in range(MAX_CARDS + 1):
            self.create(f"Rapor kontrolü taslak kayıt {index}")
        rest, _ = self.core.card_page(self.conv, self.request(), origin=self.origin, offset=MAX_CARDS)
        outside, = rest
        target = self.propose(outside, GoalRelation.CHANGE,
                              text="ZQ891 elektrik giderlerini karşılaştıran tablo").state
        others, _ = self.core.card_page(self.conv, self.request(), origin=self.origin)
        self.assertNotIn(target.card, others)

        async def decide(_hub, _profile, context, catalog, **kwargs):
            self.assertLessEqual(len(context.goal_cards), MAX_CARDS)
            self.assertIn(target.card.reference, context.goal_references,
                          "Common report words must not hide the unique ZQ891 goal.")
            self.assertIn(target.card.reference.reference_id, system_prompt(catalog, context))
            decision = self.decision(context.request, GoalRelation.CANCEL,
                                     refs=(target.card.reference,), shape=TaskShape.DIRECT)
            return BrainTurn(decision, 0, "test", "test")

        with patch("sys.stdin", io.StringIO("ZQ891 rapor kontrolü işini iptal et\n")), \
                patch("jarvis.__main__.brain_decide", decide), redirect_stdout(io.StringIO()):
            self.assertEqual(text_session(
                self.profile, perf_counter(), hub=object(), conversation_id=self.conv,
                route=SimpleNamespace(provider_id="test", model_id="test")), 0)
        self.assertEqual(self.core.read(target.identity.goal_id, self.conv, self.request(),
                                       origin=self.origin).lifecycle, GoalLifecycle.CANCELLED)
        for other in others:
            self.assertEqual(self.core.read(other.identity.goal_id, self.conv, self.request(),
                                           origin=self.origin).card, other)

    def test_semantic_overflow_goal_uses_one_snapshot_and_only_mutates_the_selected_goal(self):
        import json
        from jarvis.__main__ import text_session
        from jarvis.provider import ModelReply, ModelRoute
        self.conv = Memory(self.profile).create_conversation(datetime.now(timezone.utc))
        for index in range(MAX_CARDS + 1):
            self.create(f"Arşiv dosyası {index}")
        outside, = self.core.card_page(self.conv, self.request(), origin=self.origin,
                                       offset=MAX_CARDS)[0]
        target = self.propose(outside, GoalRelation.CHANGE,
                              text="Elektrik tüketimi çizelgesi").state
        before = self.core.observe(self.conv, self.request("Enerji harcamamızı hesaplayan işi duraklat"),
                                   origin=self.origin, include_candidates=True)
        self.assertNotIn(target.card, before.cards)
        self.assertIn(target.card, before.candidates)
        calls = []
        test = self

        class CaptureHub:
            async def generate(self, call, **kwargs):
                calls.append(call)
                if len(calls) == 1:
                    data = json.loads(call.messages[1].text)
                    test.assertEqual(len(data["candidates"]), MAX_CARDS + 1)
                    test.assertIn(target.card.reference.reference_id,
                                  {item["id"] for item in data["candidates"]})
                    return ModelReply("model", json.dumps(
                        {"ids": [target.card.reference.reference_id]}), "capture")
                test.assertEqual(len(calls), 2)
                test.assertIn(target.card.reference.reference_id, call.messages[0].text)
                test.assertNotIn(before.cards[0].reference.reference_id, call.messages[0].text)
                decision = test.decision(call.request, GoalRelation.PAUSE,
                                         refs=(target.card.reference,), shape=TaskShape.DIRECT)
                return ModelReply("model", encode_message(decision), "capture")

        with patch("sys.stdin", io.StringIO("Enerji harcamamızı hesaplayan işi duraklat\n")), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(text_session(self.profile, perf_counter(), hub=CaptureHub(),
                conversation_id=self.conv, route=ModelRoute("capture", "model", ModelAccess.LOCAL),
                catalog=Catalog(CapabilityHub()), goal_retrieval=True), 0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.core.read(target.identity.goal_id, self.conv, self.request(),
                                       origin=self.origin).lifecycle, GoalLifecycle.PAUSED)
        for other in before.cards:
            self.assertEqual(self.core.read(other.identity.goal_id, self.conv, self.request(),
                                           origin=self.origin).card, other)

    def test_semantic_goal_candidates_cannot_invent_or_refresh_a_version(self):
        import json
        from jarvis.brain import BrainContractError, shortlist_goals
        from jarvis.provider import ModelReply, ModelRoute
        self.conv = Memory(self.profile).create_conversation(datetime.now(timezone.utc))
        goals = [self.create(f"Arşiv {index}") for index in range(MAX_CARDS + 1)]
        target = max(goals, key=lambda goal: goal.identity.goal_id)
        request = self.request("Bir çalışmayı duraklat")
        observation = self.core.observe(self.conv, request, origin=self.origin, include_candidates=True)
        memory = Memory(self.profile)
        memory.record_request(self.conv, request, origin=self.origin)
        origin = replace(self.origin, available_references=tuple(
            item.reference for item in observation.cards))
        context = build_context(memory, self.conv, request, origin=origin,
                                goal_cards=observation.cards, more_goal_cards=True)
        route = ModelRoute("capture", "model", ModelAccess.LOCAL)

        class CaptureHub:
            async def generate(self, call, **kwargs):
                return ModelReply("model", json.dumps({"ids": self.ids}), "capture")

        hub = CaptureHub()
        remote = ModelRoute("remote", "model", ModelAccess.FREE_REMOTE)
        # The expanded candidate pool is not sent to a remote model without
        # the existing explicit permission, including local-with-remote-fallback.
        self.assertIs(asyncio.run(shortlist_goals(hub, self.profile, context, observation,
                                                  route=remote)), observation)
        self.assertIs(asyncio.run(shortlist_goals(hub, self.profile, context, observation,
                                                  route=route, allow_alternative=True)), observation)
        for ids in (["not-observed"], [target.card.reference.reference_id] * 2,
                    [card.reference.reference_id for card in observation.candidates]):
            hub.ids = ids
            with self.assertRaisesRegex(BrainContractError, "goal_selection_invalid"):
                asyncio.run(shortlist_goals(hub, self.profile, context, observation, route=route))
        hub.ids = [target.card.reference.reference_id]
        changed = self.propose(target.card, GoalRelation.CHANGE, text="Yeni sürüm").state
        picked = asyncio.run(shortlist_goals(hub, self.profile, context, observation, route=route))
        self.assertEqual(picked.cards, (target.card,))
        self.assertEqual(picked.versions, observation.versions)
        trusted = replace(self.origin, available_references=(target.card.reference,))
        decision = self.decision(request, GoalRelation.PAUSE, refs=(target.card.reference,),
                                 shape=TaskShape.DIRECT)
        result = self.core.resolve(decision, self.conv, origin=trusted, cards=picked.cards,
                                   observation=picked)
        self.assertEqual(result.feedback.reason, "stale_goal")
        self.assertEqual(self.core.read(target.identity.goal_id, self.conv, self.request(),
                                       origin=self.origin), changed)

    def test_overflow_target_remains_answerable_after_clarification(self):
        from jarvis.__main__ import text_session
        memory = Memory(self.profile)
        self.conv = memory.create_conversation(datetime.now(timezone.utc))
        for index in range(MAX_CARDS + 1):
            self.create(f"Kullanıcı Q{index:03d} için ayrıntılı kıyaslamalı rapor hazırlanmasını istiyor.")
        first, _ = self.core.card_page(self.conv, self.request(), origin=self.origin)
        rest, _ = self.core.card_page(self.conv, self.request(), origin=self.origin, offset=MAX_CARDS)
        target, = rest
        name = target.intent.split()[1]
        calls = []

        async def decide(_hub, _profile, context, catalog, **kwargs):
            calls.append(context)
            if len(calls) == 1:
                self.assertNotIn(target, context.goal_cards)
                decision = self.decision(context.request, GoalRelation.CANCEL,
                                         missing=("goal",), shape=TaskShape.DIRECT)
            else:
                question, = context.goal_questions
                self.assertIn(target, context.goal_cards)
                self.assertIn(target.reference.reference_id, system_prompt(catalog, context))
                decision = self.decision(context.request, GoalRelation.CANCEL,
                                         refs=(question.reference, target.reference), shape=TaskShape.DIRECT)
            return BrainTurn(decision, 0, "test", "test")

        out = io.StringIO()
        for utterance in ("Onu iptal et", name.lower() + " raporu olan"):
            with patch("sys.stdin", io.StringIO(utterance + "\n")), \
                    patch("jarvis.__main__.brain_decide", decide), redirect_stdout(out):
                self.assertEqual(text_session(
                    self.profile, perf_counter(), hub=object(), conversation_id=self.conv,
                    route=SimpleNamespace(provider_id="test", model_id="test")), 0)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.core.questions(self.conv, self.request(), origin=self.origin), ())
        self.assertEqual(self.core.read(target.identity.goal_id, self.conv, self.request(),
                                       origin=self.origin).lifecycle, GoalLifecycle.CANCELLED)
        for card in first:
            self.assertEqual(self.core.read(card.identity.goal_id, self.conv, self.request(),
                                           origin=self.origin).card, card)
        # The displayed bare ID can retrieve even a target whose words don't overlap.
        request = self.request(target.identity.goal_id)
        with patch.object(self.core, "_transaction", wraps=self.core._transaction) as snapshot:
            related, _ = self.core.relevant_cards(self.conv, request, origin=self.origin)
        self.assertIn(target.identity, tuple(card.identity for card in related))
        snapshot.assert_called_once_with()

    def test_cancel_without_open_goals_leaves_no_unanswerable_question(self):
        from jarvis.__main__ import text_session
        memory = Memory(self.profile)
        self.conv = memory.create_conversation(datetime.now(timezone.utc))

        async def decide(_hub, _profile, context, catalog, **kwargs):
            self.assertFalse(context.goal_questions)
            if not context.goal_cards:
                prompt = system_prompt(catalog, context)
                self.assertIn("duraklatma pause, sürdürme resume, iptal cancel.", prompt)
                self.assertIn("Hedef görünmese de ilişkiyi koru: pause/resume/cancel için task_shape=direct ve tek goal "
                              'referansı veya references=[], missing_fields=["goal"].', prompt)
            return BrainTurn(self.decision(context.request, GoalRelation.CANCEL,
                                           missing=("goal",), shape=TaskShape.DIRECT),
                             0, "test", "test")

        for has_closed_history in (False, True):
            if has_closed_history:
                goal = self.create("Önceki rapor")
                self.propose(goal.card, GoalRelation.CANCEL)
            out = io.StringIO()
            with patch("sys.stdin", io.StringIO("Bekleyen işi iptal et\n")), \
                    patch("jarvis.__main__.brain_decide", decide), redirect_stdout(out):
                self.assertEqual(text_session(
                    self.profile, perf_counter(), hub=object(), conversation_id=self.conv,
                    route=SimpleNamespace(provider_id="test", model_id="test")), 0)
            self.assertIn("İptal edilecek açık hedef yok.", out.getvalue())
            self.assertEqual(self.core.questions(self.conv, self.request(), origin=self.origin), ())


    def test_multi_turn_device_clarification_uses_only_committed_user_inputs(self):
        from jarvis.__main__ import text_session
        from jarvis.decision import LocalEffect
        from jarvis.resource_probe import ResourceSnapshot
        from jarvis.windows_device import Level

        class Interactive(io.StringIO):
            def isatty(self):
                return True

        for label, final, accepted, expected in (
                ("Ses", "%35", True, True),
                ("%35", "Ses", True, True),
                ("Ekran", "%35", True, False),
                ("Ses", "%35", False, False),
                ("Ses değil", "%35", True, False)):
            with self.subTest(label=label, final=final, accepted=accepted):
                memory = Memory(self.profile)
                conv = memory.create_conversation(datetime.now(timezone.utc))
                selected_id = []
                writes = []
                current = 20

                async def decide(_hub, _profile, context, _catalog, **kwargs):
                    request = context.request
                    if request.text == "Bir cihazın seviyesini değiştirmek istiyorum.":
                        decision = self.decision(request, intent="Cihaz seviyesi değişikliği",
                            shape=TaskShape.DIRECT, missing=("level", "device"))
                    elif request.text == "Merhaba" or (request.text == label and not accepted):
                        decision = BrainDecision(request, DecisionKind.CHAT, "Sohbet", reply="Tamam.")
                    else:
                        card, = context.goal_cards
                        selected_id.append(card.identity.goal_id)
                        if request.text == label:
                            # Even if the model still calls both fields missing, the
                            # committed user answer is available as local evidence.
                            decision = self.decision(request, GoalRelation.CONTINUE,
                                intent="Cihaz seviyesi değişikliği", shape=TaskShape.DIRECT,
                                refs=(card.reference,), missing=("level", "device"))
                        else:
                            decision = BrainDecision(request, DecisionKind.TASK, "Sesi yüzde 35 yap",
                                GoalRelation.CONTINUE, domain_id="pc", task_shape=TaskShape.DIRECT,
                                references=(card.reference,),
                                action=ActionProposal("pc.set_volume", (Argument("level", 35),)),
                                local_effect=LocalEffect("audio", "set", 35))
                    return BrainTurn(decision, 0, "gemini", "gemini-3.5-flash-lite")

                def read_level(capability):
                    self.assertEqual(capability, "pc.set_volume")
                    return Level("fixture-audio", current)

                def write_level(capability, target, value):
                    nonlocal current
                    writes.append((capability, target, value))
                    current = value

                output = io.StringIO()
                with patch("sys.stdin", Interactive(
                        f"Bir cihazın seviyesini değiştirmek istiyorum.\n{label}\nMerhaba\n{final}\n")), \
                        patch("jarvis.__main__.WindowsDevice") as device, \
                        patch("jarvis.__main__.WindowsResourceProbe") as resources, \
                        patch("jarvis.__main__.brain_decide", decide), redirect_stdout(output):
                    resources.return_value.sample.return_value = ResourceSnapshot(None, None)
                    device.return_value.read_level.side_effect = read_level
                    device.return_value.write_level.side_effect = write_level
                    self.assertEqual(text_session(
                        self.profile, perf_counter(), hub=object(), conversation_id=conv,
                        route=SimpleNamespace(provider_id="gemini", model_id="gemini-3.5-flash-lite")), 0)
                card, = self.core.cards(conv, self.request(), origin=self.origin)
                self.assertEqual(set(selected_id), {card.identity.goal_id})
                if expected:
                    self.assertEqual(writes, [("pc.set_volume", "fixture-audio", 35)])
                    self.assertEqual(card.lifecycle, GoalLifecycle.SUCCEEDED)
                    self.assertIn("gözlenen=35", output.getvalue())
                else:
                    self.assertEqual(writes, [])
                    self.assertEqual(card.lifecycle, GoalLifecycle.WAITING)
                    self.assertEqual(current, 20)

    def test_direct_clarification_rejects_uncommitted_or_stale_answer_identity(self):
        from jarvis.core import Authorization
        from jarvis.decision import LocalEffect
        from jarvis.windows_worker import WindowsWorker

        memory = Memory(self.profile)
        conv = memory.create_conversation(datetime.now(timezone.utc))
        initial = self.request("Cihaz seviyesini değiştir")
        memory.record_request(conv, initial, origin=self.origin)
        waiting = self.core.resolve(self.decision(initial, shape=TaskShape.DIRECT,
            missing=("device", "level")), conv, origin=self.origin, cards=()).state
        origin = replace(self.origin, available_references=(waiting.card.reference,))
        label = self.request("Ses", origin=origin)
        memory.record_request(conv, label, origin=origin)
        partial = self.core.resolve(self.decision(label, GoalRelation.CONTINUE,
            refs=(waiting.card.reference,), shape=TaskShape.DIRECT, missing=("level",)),
            conv, origin=origin, cards=(waiting.card,)).state
        independent = self.request("Ses", origin=origin)
        memory.record_request(conv, independent, origin=origin)
        # The same literal answer from a different turn is not interchangeable.
        origin = replace(origin, available_references=(partial.card.reference,))
        answer = self.request("%35", origin=origin)
        self.core = GoalCore(self.profile)
        decision = BrainDecision(answer, DecisionKind.TASK, "Ses seviyesi 35", GoalRelation.CONTINUE,
            domain_id="pc", task_shape=TaskShape.DIRECT, references=(partial.card.reference,),
            action=ActionProposal("pc.set_volume", (Argument("level", 35),)),
            local_effect=LocalEffect("audio", "set", 35))
        result = self.core.resolve(decision, conv, origin=origin, cards=(partial.card,))
        scope = TrustedScope(answer.profile_id, answer.session_id, request_id=answer.request_id,
                             available_references=(partial.card.reference,))
        evidence = memory.requests_at(conv, (result.direct_origin_request_id,
                                              *result.direct_answer_request_ids))
        self.assertEqual(evidence, (initial, label))
        instruction = Instruction(answer, local_direct=True, clarification_origin=evidence[0],
                                  clarification_answers=evidence[1:])
        auth = apply(decision, WindowsWorker.catalog, scope, instruction=instruction)
        self.assertIsInstance(auth, Authorization)
        for invalid in (replace(auth, clarification_answer_ids=()),
                        replace(auth, clarification_answer_ids=(independent.request_id,))):
            with self.assertRaisesRegex(GoalConflict, "stale_clarification"):
                self.core.begin_direct(invalid, conv, origin=origin, pending_goal=result.direct_goal)
        self.assertEqual(self.core.read(partial.identity.goal_id, conv, answer, origin=origin), partial)
        unrelated_conv = memory.create_conversation(datetime.now(timezone.utc))
        self.assertEqual(memory.requests_at(unrelated_conv, (initial.request_id, label.request_id)), ())
        memory.forget_conversation(conv)
        self.assertEqual(memory.requests_at(conv, (initial.request_id, label.request_id)), ())

    def test_replayed_short_request_reaches_worker_only_once(self):
        from unittest.mock import Mock
        from jarvis.__main__ import text_session
        from jarvis.decision import LocalEffect
        from jarvis.windows_device import Level

        desktop = Mock()
        delivered = []
        model_calls = []

        def configure(origin, *_args):
            delivered.append(origin.create(uuid4().hex, datetime.now(timezone.utc),
                                           text="Ekranın parlaklığını yüzde 48 yapar mısın?"))
        desktop.configure.side_effect = configure
        desktop.requests.side_effect = lambda: iter((delivered[0], delivered[0]))

        async def decide(_hub, _profile, context, _catalog, **kwargs):
            model_calls.append(context.request.request_id)
            return BrainTurn(BrainDecision(
                context.request, DecisionKind.TASK, "Kullanıcı ekran parlaklığını 48 yapmamı istiyor.",
                GoalRelation.NEW, domain_id="pc", task_shape=TaskShape.DIRECT,
                action=ActionProposal("pc.set_brightness", (Argument("level", 48),)),
                local_effect=LocalEffect("screen", "set", 48),
            ), 0, "gemini", "gemini-3.5-flash-lite")

        failed = None
        with patch("jarvis.__main__.WindowsDevice") as device, \
                patch("jarvis.__main__.brain_decide", decide), redirect_stdout(io.StringIO()):
            instance = device.return_value
            instance.read_level.side_effect = [Level("test-screen", 20), Level("test-screen", 48)] * 2
            try:
                result = text_session(
                    self.profile, perf_counter(), hub=object(), desktop=desktop,
                    route=SimpleNamespace(provider_id="gemini", model_id="gemini-3.5-flash-lite"))
            except ValueError as error:
                failed = error
        instance.write_level.assert_called_once_with("pc.set_brightness", "test-screen", 48)
        self.assertIsNone(failed)
        self.assertEqual(result, 0)
        self.assertEqual(model_calls, [delivered[0].request_id])
        desktop.reply.assert_called_once()
        memory = Memory(self.profile)
        conversation, = memory.conversations()
        turn, = memory.history(conversation)
        self.assertEqual(turn.request.request_id, delivered[0].request_id)
        card, = self.core.cards(conversation, self.request(), origin=self.origin)
        self.assertEqual(card.lifecycle, GoalLifecycle.SUCCEEDED)

    def test_goal_question_uses_versions_seen_before_brain_decides(self):
        from jarvis.__main__ import text_session
        self.conv = Memory(self.profile).create_conversation(datetime.now(timezone.utc))
        first = self.create("Piyasa raporu")
        second = self.create("Dosya araştırması")
        during = []

        async def decide(_hub, _profile, context, _catalog, **kwargs):
            request = context.request
            if not during:
                self.assertIn(first.card, context.goal_cards)
                revised = self.propose(first.card, GoalRelation.CHANGE, text="Yeni piyasa kapsamı").state
                during.append(revised)
                decision = self.decision(request, GoalRelation.CANCEL,
                                         missing=("goal",), shape=TaskShape.DIRECT)
            else:
                question, = context.goal_questions
                self.assertIn(during[0].card, context.goal_cards)
                decision = self.decision(request, GoalRelation.CANCEL,
                                         refs=(question.reference, during[0].card.reference),
                                         shape=TaskShape.DIRECT)
            return BrainTurn(decision, 0, "test", "test")

        out = io.StringIO()
        with patch("sys.stdin", io.StringIO("Bir hedefi iptal etmek istiyorum\nPiyasa olanı\n")), \
                patch("jarvis.__main__.brain_decide", decide), redirect_stdout(out):
            self.assertEqual(text_session(
                self.profile, perf_counter(), hub=object(), conversation_id=self.conv,
                route=SimpleNamespace(provider_id="test", model_id="test")), 0)
        revised, = during
        self.assertEqual(self.core.read(first.identity.goal_id, self.conv, self.request(),
                                       origin=self.origin), revised)
        self.assertEqual(self.core.read(second.identity.goal_id, self.conv, self.request(),
                                       origin=self.origin), second)
        question, = self.core.questions(self.conv, self.request(), origin=self.origin)
        self.assertIn(first.card.reference, question.candidate_references)
        self.assertNotIn(revised.card.reference, question.candidate_references)
        self.assertIn("önceki sorunun güncel adayı değil", out.getvalue())

    def test_concurrent_request_delivery_has_one_memory_claim(self):
        conversation = Memory(self.profile).create_conversation(datetime.now(timezone.utc))
        request = self.request()
        barrier = threading.Barrier(2)

        def claim():
            memory = Memory(self.profile)
            barrier.wait(timeout=5)
            return memory.record_request(conversation, request, origin=self.origin)

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(claim) for _ in range(2)]
            results = [job.result(timeout=10) for job in jobs]
        self.assertCountEqual(results, [True, False])
        self.assertFalse(Memory(self.profile).record_request(conversation, request, origin=self.origin))

    def test_ingress_reconciles_committed_source_answer_before_brain(self):
        from jarvis.__main__ import text_session
        memory = Memory(self.profile)
        self.conv = memory.create_conversation(datetime.now(timezone.utc))
        question_request = self.request("Hangi kaynak?")
        memory.record_request(self.conv, question_request, origin=self.origin)
        memory.ask(self.conv, question_request.request_id, reference_kind="last_output",
                   asked_at=question_request.created_at)
        source = ContextReference("last_output", uuid4().hex)
        origin = replace(self.origin, available_references=(source,))
        answer = self.request("İlk kaynak", origin=origin)
        memory.record_request(self.conv, answer, origin=origin)
        committed = self.core.resolve(
            self.decision(answer, GoalRelation.CONTINUE, refs=(source,)),
            self.conv, origin=origin, cards=(), source_question_id=question_request.request_id)
        self.assertIsNotNone(committed.state)
        self.assertIsNotNone(memory.open_question(self.conv))
        calls = []
        async def decide(_hub, _profile, context, _catalog, **kwargs):
            calls.append(context)
            self.assertIsNone(context.open_question)
            return BrainTurn(BrainDecision(context.request, DecisionKind.CHAT,
                                           "Sohbet", reply="Selam"), 100, "test", "test")
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO("Selam\n")), \
                patch("jarvis.__main__.brain_decide", decide), redirect_stdout(output):
            code = text_session(self.profile, perf_counter(), hub=object(),
                                route=SimpleNamespace(provider_id="test", model_id="test"),
                                conversation_id=self.conv)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(memory.open_question(self.conv))
        self.assertEqual(self.core.cards(self.conv, self.request(), origin=self.origin),
                         (committed.state.card,))
