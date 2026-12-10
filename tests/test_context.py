"""Actual Memory snapshots; context is not reference or permission authority."""

from dataclasses import replace
from datetime import datetime, timezone, timedelta
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from jarvis.context import build_context
from jarvis.memory import Memory
from jarvis.paths import ProfilePaths
from jarvis.request import ContextReference, RequestOrigin, RequestSource


class ContextTests(unittest.TestCase):
    def test_current_request_history_and_selected_attachments_remain_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = ProfilePaths(Path(directory) / "profile-a")
            memory = Memory(profile)
            now = datetime.now(timezone.utc)
            old_ref = ContextReference("file", "old-private-file")
            current_ref = ContextReference("file", "selected-private-file")
            origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.TEXT,
                                    (old_ref, current_ref))
            conv = memory.create_conversation(now)
            first = origin.create(uuid4().hex, now, text="private earlier", context=(old_ref,))
            current = origin.create(uuid4().hex, now + timedelta(seconds=1), text="private current",
                                    context=(current_ref,))
            later = origin.create(uuid4().hex, now + timedelta(seconds=2), text="private later")
            for request in (first, current, later):
                memory.record_request(conv, request, origin=origin)
            preference = memory.set_preference("length", "short", updated_at=now)
            context = build_context(memory, conv, current, origin=origin)
            self.assertIs(context.request, current)
            self.assertEqual(tuple(turn.request for turn in context.history), (first,))
            self.assertEqual(context.preferences, (preference,))
            self.assertEqual(context.selected_references, (current_ref,))
            self.assertNotIn("private", repr(context))
            with self.assertRaises(ValueError):
                build_context(memory, conv, current, origin=replace(origin, available_references=()))
            with self.assertRaises(ValueError):
                build_context(memory, memory.create_conversation(now), current, origin=origin)
            with self.assertRaises(ValueError):
                build_context(memory, conv, replace(current, text="changed"), origin=origin)
