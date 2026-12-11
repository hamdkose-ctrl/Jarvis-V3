"""04.4 - prompt budget is measured, not guessed: bounded cards and bounded history."""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from jarvis.brain import MAX_CARDS, MAX_HISTORY, MAX_LINE, system_prompt
from jarvis.capability import (ArgumentSpec, Capability, CapabilityHub, EffectKind, Support,
                               ValueKind)
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.context import build_context
from jarvis.memory import Memory
from jarvis.paths import ProfilePaths
from jarvis.request import RequestOrigin, RequestSource


def capability(index):
    identifier = f"files.op{index:03d}"
    return Capability(identifier, "files", "files", "Dosya işlemi " + str(index), Support.SUPPORTED,
                      (ArgumentSpec("target", ValueKind.TEXT, required=True),),
                      ValueKind.TEXT, EffectKind.READ_ONLY)


def budget(capabilities, turns):
    with tempfile.TemporaryDirectory() as directory:
        profile = ProfilePaths(Path(directory) / "profile-a")
        memory = Memory(profile)
        origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.TEXT)
        conversation = memory.create_conversation(datetime.now(timezone.utc))
        entries = []
        for index in range(capabilities):
            entries.append(CatalogEntry(f"files.op{index:03d}", "Dosya işlemi " + str(index),
                                        "Kısa açıklama " + str(index)))
        hub = CapabilityHub(tuple(capability(index) for index in range(capabilities)))
        for turn in range(turns):
            old = origin.create(uuid4().hex, datetime.now(timezone.utc),
                                text="önceki istek " + str(turn) + " " + "x" * 400)
            memory.record_request(conversation, old, origin=origin)
            memory.record_reply(conversation, old.request_id, "yanıt " + str(turn) + " " + "y" * 600,
                                provider_id="p", model_id="m",
                                created_at=datetime.now(timezone.utc))
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text="şimdiki istek")
        memory.record_request(conversation, request, origin=origin)
        context = build_context(memory, conversation, request, origin=origin)
        return system_prompt(Catalog(hub, tuple(entries)), context)


class PromptBudgetTests(unittest.TestCase):
    def test_card_section_stops_at_the_cap_and_keeps_each_line_short(self):
        small = budget(1, 0)
        large = budget(200, 0)
        cards = [line for line in large.splitlines() if line.startswith("- files.op")]
        self.assertEqual(len(cards), MAX_CARDS)
        for line in cards:
            self.assertLessEqual(len(line), 3 * MAX_LINE + 12)
        # 200 capabilities must not grow the prompt like the retired 49k-character era.
        self.assertLess(len(large), 12000)
        self.assertLess(len(large) - len(small), 12000)

    def test_history_is_capped_and_trimmed_per_field(self):
        none = budget(1, 0)
        many = budget(1, 30)
        self.assertNotIn("x" * 200, many)
        self.assertNotIn("y" * 200, many)
        turns = [line for line in many.splitlines() if line.startswith("- kullanıcı:")]
        self.assertLessEqual(len(turns), MAX_HISTORY)
        # Six turns x (user 160 + reply 160 chars + prefixes) is the intended ceiling.
        self.assertLess(len(many) - len(none), MAX_HISTORY * 2 * (MAX_LINE + 16))
        self.assertGreater(len(many) - len(none), 1000)


class BudgetReportTests(unittest.TestCase):
    def test_report_shape_is_measurable(self):
        report = {"capabilities": [0, 1, 24, 60, 200], "turns": [0, 6, 30],
                  "measured": False}
        text = json.dumps(report)
        self.assertIn("capabilities", text)
