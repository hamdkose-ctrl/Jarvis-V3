"""04.3 - Turkish holdout stays out of the prompt and never ships in the package."""

import json
import runpy
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from jarvis.brain import decide, system_prompt
from jarvis.capability import CapabilityHub
from jarvis.catalog import Catalog
from jarvis.context import build_context
from jarvis.decision import DecisionKind
from jarvis.memory import Memory
from jarvis.paths import ProfilePaths
from jarvis.request import RequestOrigin, RequestSource

HOLDOUT = Path(__file__).parent / "holdout" / "turkish_brain.jsonl"
CATEGORIES = {"negation", "quotation", "question", "command", "irony", "typo",
              "compound", "contradiction", "long", "relation", "audit", "temporal"}
KINDS = {"chat", "explanation", "task", "audit"}
RELATIONS = {"new", "continue", "add", "change", "pause", "resume", "cancel"}
SHAPES = {"direct", "batch", "long", "scheduled"}


def cases():
    for path in (HOLDOUT, HOLDOUT.with_name("library.jsonl"), HOLDOUT.with_name("communication.jsonl")):
        with path.open(encoding="utf-8") as handle:
            yield from (json.loads(line) for line in handle if line.strip())


class HoldoutCorpusTests(unittest.TestCase):
    def test_unscored_shapes_and_failures_cannot_inflate_accuracy(self):
        measure = runpy.run_path(str(HOLDOUT.parents[2] / "scripts" / "measure_brain_holdout.py"))
        rows = [{"shape_ok": None}, {"shape_ok": True}, {"shape_ok": False}]
        self.assertEqual(measure["accuracy"](rows, "shape"), 0.5)
        self.assertIsNone(measure["accuracy"](rows[:1], "shape"))
        correct = measure["fully_correct"]
        row = dict(outcome="ok", kind_ok=True, relation_ok=True, shape_ok=None,
                   action_ok=None, forbidden_hit=False)
        self.assertTrue(correct(row))
        self.assertFalse(correct(dict(row, action_ok=False)))
        self.assertFalse(correct(dict(row, communication_ok=False)))
        self.assertFalse(correct(dict(row, forbidden_hit=True)))
        self.assertFalse(correct({"outcome": "error"}))

    def test_every_case_is_a_typed_expectation_not_a_prompt_copy(self):
        seen = set()
        for case in cases():
            self.assertNotIn(case["id"], seen)
            seen.add(case["id"])
            self.assertIn(case["category"], CATEGORIES)
            self.assertTrue(case["text"].strip())
            self.assertTrue(case["expect_kind"])
            self.assertTrue(set(case["expect_kind"]) <= KINDS)
            if "expect_communication" in case:
                self.assertTrue(case["expect_communication"])
                for label in case["expect_communication"]:
                    self.assertIn(DecisionKind(label).family.value, case["expect_kind"])
            self.assertTrue(set(case.get("expect_relation", [])) <= RELATIONS)
            self.assertTrue(set(case.get("expect_shape", [])) <= SHAPES)
            self.assertTrue(set(case.get("forbidden_kind", [])) <= KINDS)
            self.assertLessEqual(len(case["text"]), 300)
        self.assertEqual(CATEGORIES, {case["category"] for case in cases()})

    def test_holdout_text_never_reaches_the_system_prompt(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = ProfilePaths(Path(directory) / "profile-a")
            memory = Memory(profile)
            origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.TEXT)
            conversation = memory.create_conversation(datetime.now(timezone.utc))
            request = origin.create(uuid4().hex, datetime.now(timezone.utc), text="Merhaba.")
            memory.record_request(conversation, request, origin=origin)
            context = build_context(memory, conversation, request, origin=origin)
            prompt = system_prompt(Catalog(CapabilityHub()), context)
        for case in cases():
            words = case["text"].split()
            self.assertNotIn(case["text"], prompt)
            for start in range(max(1, len(words) - 3)):
                window = " ".join(words[start:start + 4])
                if len(window) > 20:
                    self.assertNotIn(window, prompt, case["id"])

    def test_production_sources_do_not_reference_the_holdout(self):
        sources = Path(__file__).parents[1] / "src" / "jarvis"
        for path in sources.glob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("holdout", text.lower(), path.name)
            self.assertNotIn("turkish_brain", text, path.name)

    def test_corpus_contains_no_secret_or_profile_path(self):
        for case in cases():
            self.assertNotIn("Users\\", case["text"])
            self.assertNotIn("api_key", case["text"].lower())
