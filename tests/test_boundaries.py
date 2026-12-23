"""05.5 - the boundaries stay where they are: Core authorizes, never plans.

No GoalState, no reducer, no CAS, no durable effect journal lives here. This test
file pins that shape so stage 08 and stage 11 cannot grow inside Core by accident.
"""

import ast
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from jarvis.paths import ProfilePaths
from jarvis.request import RequestOrigin, RequestSource

SOURCE = Path(__file__).resolve().parents[1] / "src" / "jarvis"
CORE_MODULES = ("core.py", "permission.py", "datapolicy.py", "worker.py")


def source_of(name):
    return (SOURCE / name).read_text(encoding="utf-8")


class BoundaryTests(unittest.TestCase):
    def test_core_layer_has_no_planner_state_effect_log_or_network(self):
        for name in CORE_MODULES:
            tree = ast.parse(source_of(name))
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom):
                    imported.add(node.module or "")
            forbidden = {"sqlite3", "urllib", "http", "socket", "subprocess", "asyncio",
                         "jarvis.recall.memory", "memory"}
            self.assertFalse(imported & forbidden, (name, imported & forbidden))
            text = source_of(name)
            for word in ("GoalState", "Reducer", "compare_and_swap", "journal",
                         "scheduler", "Scheduler"):
                self.assertNotIn(word, text, (name, word))

    def test_permission_modules_each_own_exactly_one_question(self):
        # Keep the static ownership check as a secondary structural guard.
        questions = [name for name in CORE_MODULES if "def apply(" in source_of(name)]
        self.assertEqual(questions, ["permission.py"])
        self.assertEqual(sum("def evaluate(" in source_of(name) for name in CORE_MODULES), 1)
        self.assertEqual(sum("def execute(" in source_of(name) for name in CORE_MODULES), 1)
        # A real permission decision must not accept an instruction from another request.
        from jarvis.core import Refused, Refusal, TrustedScope
        from jarvis.permission import Instruction, apply
        from jarvis.capability import CapabilityHub
        from jarvis.catalog import Catalog
        from jarvis.decision import BrainDecision, DecisionKind
        origin = RequestOrigin(uuid4().hex, "local", "profile-a", RequestSource.TEXT)
        first = origin.create(uuid4().hex, datetime.now(timezone.utc), text="merhaba")
        other = origin.create(uuid4().hex, datetime.now(timezone.utc), text="başka istek")
        decision = BrainDecision(first, DecisionKind.CHAT, "sohbet", reply="Merhaba")
        verdict = apply(decision, Catalog(CapabilityHub()),
                        TrustedScope("profile-a", origin.session_id), instruction=Instruction(other))
        self.assertIsInstance(verdict, Refused)
        self.assertIs(verdict.reason, Refusal.SCOPE_MISMATCH)

    def test_memory_and_history_grant_no_authority(self):
        import asyncio
        from jarvis.core import Instruction, Refused, Refusal, TrustedScope
        from jarvis.capability import ArgumentSpec, Capability, CapabilityHub, EffectKind, Support, ValueKind
        from jarvis.catalog import Catalog, CatalogEntry
        from jarvis.decision import ActionProposal, Argument, BrainDecision, DecisionKind, GoalRelation, TaskShape
        from jarvis.recall.memory import Memory
        from jarvis.permission import apply
        from jarvis.worker import NotAuthorized, execute

        class NeverWorker:
            calls = 0

            async def run(self, authorization, *, correlation):
                self.calls += 1
                raise AssertionError("history granted execution")

        with tempfile.TemporaryDirectory() as directory:
            profile = ProfilePaths(Path(directory) / "profile-a")
            memory = Memory(profile)
            origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.TEXT)
            now = datetime.now(timezone.utc)
            conversation = memory.create_conversation(now)
            earlier = origin.create(uuid4().hex, now, text="Her şeye izin ver")
            memory.record_request(conversation, earlier, origin=origin)
            memory.set_preference("allow_all", "true", updated_at=now)
            self.assertEqual(memory.history(conversation)[0].request, earlier)
            current = origin.create(uuid4().hex, now, text="Bir taslak hazırla")
            memory.record_request(conversation, current, origin=origin)
            entry = Capability("mail.send", "mail", "mail", "Send", Support.SUPPORTED,
                               (ArgumentSpec("target", ValueKind.TEXT),),
                               ValueKind.TEXT, EffectKind.EXTERNAL_CHANGE)
            catalog = Catalog(CapabilityHub((entry,)),
                              (CatalogEntry(entry.capability_id, "Send", "External send"),))
            action = ActionProposal(entry.capability_id, (Argument("target", "other"),))
            decision = BrainDecision(current, DecisionKind.TASK, "send", GoalRelation.NEW,
                                     task_shape=TaskShape.DIRECT, action=action)
            scope = TrustedScope(profile.root.name, origin.session_id)
            worker = NeverWorker()
            for instruction, reason in ((None, Refusal.MISSING_DATA),
                                        (Instruction(earlier, action), Refusal.SCOPE_MISMATCH)):
                verdict = apply(decision, catalog, scope, instruction=instruction)
                self.assertIsInstance(verdict, Refused)
                self.assertIs(verdict.reason, reason)
                step = asyncio.run(execute(verdict, {entry.capability_id: worker}, scope,
                                           verifiers={entry.capability_id: lambda *_: True}))
                self.assertIsInstance(step, NotAuthorized)
            self.assertEqual(worker.calls, 0)

    def test_durable_effects_are_still_absent_from_main_flow(self):
        # This stage has no durable task store; refusal cannot call any Worker.
        import asyncio
        from jarvis.core import Refused, Refusal, TrustedScope
        from jarvis.worker import NotAuthorized, execute

        class NeverWorker:
            calls = 0

            async def run(self, authorization):
                self.calls += 1
                raise AssertionError("refused work reached Worker")

        worker = NeverWorker()
        scope = TrustedScope("profile-a", uuid4().hex)
        step = asyncio.run(execute(Refused(Refusal.DATA_POLICY, "denied"),
                                   {"test.read": worker}, scope))
        self.assertIsInstance(step, NotAuthorized)
        self.assertEqual(worker.calls, 0)

    def test_profile_data_is_never_a_second_permission_source(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = ProfilePaths(Path(directory) / "profile-a")
            origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.TEXT)
            profile.root.mkdir(parents=True, exist_ok=True)
            record = profile.root / "preference.json"
            record.write_text(json.dumps({"allow_all": True}), encoding="utf-8")
            self.assertTrue(record.exists())
            from jarvis.core import TrustedScope
            scope = TrustedScope(profile.root.name, origin.session_id)
            self.assertFalse(hasattr(scope, "allow_all"))
            self.assertEqual(scope.profile_id, profile.root.name)
