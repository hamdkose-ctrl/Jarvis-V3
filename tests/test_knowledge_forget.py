import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from jarvis.paths import ProfilePaths
from jarvis.recall.context import build_context
from jarvis.recall.memory import Memory
from jarvis.request import RequestOrigin, RequestSource


class KnowledgeForgetTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.local_data = Path(folder.name)
        self.profile = ProfilePaths(self.local_data / "Jarvis-V3" / "development" / "profiles" / "default")
        self.memory = Memory(self.profile)
        self.now = datetime.now(timezone.utc)
        self.origin = RequestOrigin(uuid4().hex, "local", "default", RequestSource.TEXT)
        self.source, self.chosen, self.other = [
            self.memory.create_conversation(self.now) for _ in range(3)
        ]
        self.source_turn = self.add(self.source, "synthetic-value")
        self.chosen_turn = self.add(self.chosen, "synthetic-value")
        self.add(self.other, "independent")
        self.add(self.other, "synthetic-value")
        self.fact = self.memory.set_knowledge(
            "selected", "synthetic-value", source=self.source_turn, updated_at=self.now
        )
        self.keep = self.memory.set_knowledge(
            "other", "keep", source=self.source, updated_at=self.now
        )
        self.document = self.profile.root / "test-document.txt"
        self.document.write_text("keep", encoding="utf-8")

    def add(self, conversation, value, sources=()):
        request_id = uuid4().hex
        req = self.origin.create(request_id, self.now, text=value)
        self.memory.record_request(conversation, req, origin=self.origin)
        self.memory.record_reply(
            conversation, request_id, value, provider_id="test", model_id="test",
            created_at=self.now, memory_sources=sources,
        )
        return request_id

    def preview(self):
        return self.memory.preview_knowledge_forget(
            self.fact.key, expected_version=self.fact.version, conversation_id=self.chosen
        )

    def test_scope_reopens_without_old_context_and_preserves_other_data(self):
        plan = self.preview()
        self.assertEqual(dict(plan.conversations), {self.source: 2, self.chosen: 2})
        self.assertTrue(self.memory.apply_knowledge_forget(plan))
        reopened = Memory(self.profile)
        self.assertEqual(reopened.history(self.source), ())
        self.assertEqual(reopened.history(self.chosen), ())
        self.assertEqual([row.reply for row in reopened.history(self.other)],
                         ["independent", "synthetic-value"])
        self.assertEqual(reopened.knowledge(), (self.keep,))
        self.assertEqual(self.document.read_text(encoding="utf-8"), "keep")
        with self.assertRaises(ValueError):
            reopened.record_reply(self.chosen, self.chosen_turn, "synthetic-value",
                                  provider_id="p", model_id="m", created_at=self.now)
        req = self.origin.create(uuid4().hex, self.now, text="continue")
        reopened.record_request(self.chosen, req, origin=self.origin)
        context = build_context(reopened, self.chosen, req, origin=self.origin)
        self.assertEqual(context.model_history, ())
        self.assertEqual(context.model_question_sources, ())
        from jarvis.brain import system_prompt
        from jarvis.capability import CapabilityHub
        from jarvis.catalog import Catalog
        self.assertNotIn("synthetic-value", system_prompt(Catalog(CapabilityHub()), context))

    def test_cancellation_eof_and_interrupt_before_approval_change_nothing(self):
        from jarvis.recall.forget_prompt import confirm_knowledge_forget
        request = dict(key=self.fact.key, expected_version=self.fact.version,
                       conversation_id=self.chosen)
        for answer in ("hayir\n", ""):
            with self.subTest(answer=answer):
                out = StringIO()
                self.assertEqual(confirm_knowledge_forget(
                    self.memory, request, input_stream=StringIO(answer), output=out
                ), 1)
                self.assertIn(f"{self.source}: 2", out.getvalue())
                self.assertIn(f"{self.chosen}: 2", out.getvalue())
        with patch("sys.stdin.readline", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                confirm_knowledge_forget(self.memory, request, input_stream=sys.stdin,
                                         output=StringIO())
        self.assertEqual(self.memory.history(self.chosen)[0].reply, "synthetic-value")
        self.assertIn(self.fact, self.memory.knowledge())

    def test_rollback_if_interrupted_after_delete_starts(self):
        plan = self.preview()
        with patch.object(Memory, "_invalidate_replies", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.memory.apply_knowledge_forget(plan)
        self.assertIn(self.fact, Memory(self.profile).knowledge())
        self.assertEqual(len(self.memory.history(self.source)), 1)
        self.assertEqual(len(self.memory.history(self.chosen)), 1)

    def test_stale_preview_or_outside_dependent_reply_never_deletes(self):
        plan = self.preview()
        self.add(self.chosen, "new text")
        self.assertFalse(self.memory.apply_knowledge_forget(plan))
        self.add(self.other, "linked",
                 sources=(("knowledge", str(self.fact.version)),))
        self.assertFalse(self.memory.apply_knowledge_forget(self.preview()))
        self.assertIn(self.fact, self.memory.knowledge())
        self.assertEqual(self.memory.history(self.other)[-1].reply, "linked")

    def test_unknown_text_source_is_not_guessed_and_duplicate_scope_is_counted_once(self):
        unknown = self.memory.set_knowledge(
            "other key", "other value", source="synthetic-value", updated_at=self.now
        )
        plan = self.memory.preview_knowledge_forget(
            unknown.key, expected_version=unknown.version, conversation_id=self.chosen
        )
        self.assertEqual(plan.conversations, ((self.chosen, 2),))
        plan = self.memory.preview_knowledge_forget(
            self.fact.key, expected_version=self.fact.version, conversation_id=self.source
        )
        self.assertEqual(plan.conversations, ((self.source, 2),))

    def test_scoped_delete_keeps_a_real_core_task(self):
        from jarvis.core_goals import GoalCore
        from jarvis.decision import BrainDecision, DecisionKind, GoalRelation, TaskShape
        req = self.origin.create(uuid4().hex, self.now, text="Synthetic task")
        self.memory.record_request(self.chosen, req, origin=self.origin)
        core = GoalCore(self.profile)
        decision = BrainDecision(req, DecisionKind.TASK, "Synthetic task", GoalRelation.NEW,
                                 task_shape=TaskShape.LONG)
        goal = core.resolve(decision, self.chosen, origin=self.origin, cards=()).state
        self.assertIsNotNone(goal)
        self.assertTrue(self.memory.apply_knowledge_forget(self.preview()))
        fresh = self.origin.create(uuid4().hex, self.now, text="Check task")
        self.assertEqual(GoalCore(self.profile).read(
            goal.identity.goal_id, self.chosen, fresh, origin=self.origin), goal)

    def test_do_not_expose_a_retained_local_only_record(self):
        self.memory.prepare_model_conversation(self.source, local_only=True)
        retained = self.memory.set_knowledge("local record", "keep local", source=self.source_turn,
                                             updated_at=self.now)
        self.assertFalse(self.memory.apply_knowledge_forget(self.preview()))
        self.assertIn(retained, self.memory.knowledge())
        self.assertIn(self.fact, self.memory.knowledge())

    @unittest.skipUnless(os.name == "nt", "Windows profile lock")
    def test_windows_cli_shows_scope_before_confirm_and_reopens_clean(self):
        data = json.dumps(dict(key=self.fact.key, expected_version=self.fact.version,
                               conversation_id=self.chosen))
        cmd = [sys.executable, "-m", "jarvis", "--delete-knowledge"]
        env = dict(os.environ, LOCALAPPDATA=str(self.local_data), PYTHONIOENCODING="utf-8")
        from jarvis.__main__ import profile_owner

        with profile_owner(self.profile):
            busy = subprocess.run(cmd, env=env, input=f"{data}\nevet\n",
                                  capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(busy.returncode, 2, busy.stderr)
        self.assertIn(self.fact, self.memory.knowledge())
        for answer in ("hayır", "evet"):
            result = subprocess.run(cmd, env=env, input=f"{data}\n{answer}\n",
                                    capture_output=True, encoding="utf-8", timeout=20)
            self.assertIn(f"{self.source}: 2", result.stdout)
            self.assertIn(f"{self.chosen}: 2", result.stdout)
            self.assertIn("kopyalar kalabilir", result.stdout)
            if answer == "hayır":
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(self.fact, self.memory.knowledge())
            else:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn(self.fact, Memory(self.profile).knowledge())
                self.assertEqual(Memory(self.profile).history(self.chosen), ())

    def test_experience_attached_to_a_selected_message_blocks_deletion(self):
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(self.memory._path)) as db:
            db.execute(
                "INSERT INTO experiences (attempt_id, goal_id, conversation_id, execution_request_id, "
                "capability_id, useful, feedback, updated_at) VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
                (uuid4().hex, uuid4().hex, self.chosen, self.chosen_turn, "clock.read",
                 "test feedback", self.now.isoformat()),
            )
            db.commit()
        before = self.memory.experiences()
        self.assertEqual(len(before), 1)
        self.assertFalse(self.memory.apply_knowledge_forget(self.preview()))
        self.assertEqual(self.memory.experiences(), before)
        self.assertEqual(self.memory.history(self.chosen)[0].reply, "synthetic-value")
        self.assertIn(self.fact, self.memory.knowledge())
