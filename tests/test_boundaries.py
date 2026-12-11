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
                         "jarvis.memory", "memory"}
            self.assertFalse(imported & forbidden, (name, imported & forbidden))
            text = source_of(name)
            for word in ("GoalState", "Reducer", "compare_and_swap", "journal",
                         "scheduler", "Scheduler"):
                self.assertNotIn(word, text, (name, word))

    def test_permission_modules_each_own_exactly_one_question(self):
        core = source_of("core.py")
        self.assertIn("def authorize(", core)
        self.assertIn("def is_unverified_claim(", core)
        questions = [name for name in CORE_MODULES if "def apply(" in source_of(name)]
        self.assertEqual(questions, ["permission.py"])
        self.assertEqual(sum("def evaluate(" in source_of(name) for name in CORE_MODULES), 1)
        self.assertEqual(sum("def execute(" in source_of(name) for name in CORE_MODULES), 1)

    def test_memory_and_history_grant_no_authority(self):
        memory = source_of("memory.py")
        self.assertIn("Historical data is never permission", memory)
        # Core never reads stored history to decide; the only scope input is TrustedScope.
        self.assertIn("class TrustedScope", source_of("core.py"))
        self.assertNotIn("history(", source_of("core.py"))
        self.assertNotIn("import memory", source_of("core.py"))

    def test_durable_effects_are_still_absent_from_main_flow(self):
        config = Path(__file__).resolve().parents[1] / "ROADMAP.md"
        roadmap = config.read_text(encoding="utf-8")
        self.assertIn("08", roadmap)
        self.assertIn("11", roadmap)
        for name in CORE_MODULES:
            self.assertNotIn("effects", source_of(name))
        # No effect may be reported complete without an observed value (05.4 receipt).
        worker = source_of("worker.py")
        self.assertIn("if result.observed is None", worker)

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
