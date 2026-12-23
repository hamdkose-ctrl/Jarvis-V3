"""Actual Memory snapshots; context is not reference or permission authority."""

from dataclasses import replace
from datetime import datetime, timezone, timedelta
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from jarvis.candidates import Candidate, CandidateKind, CandidateSnapshot, Resolution
from jarvis.recall.context import SHORT_FIELD_LIMIT, build_context
from jarvis.recall.memory import Memory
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
            self.assertEqual(context.available_references, ())
            self.assertNotIn("private", repr(context))
            with self.assertRaises(ValueError):
                build_context(memory, conv, current, origin=replace(origin, available_references=()))
            with self.assertRaises(ValueError):
                build_context(memory, memory.create_conversation(now), current, origin=origin)
            with self.assertRaises(ValueError):
                build_context(memory, conv, replace(current, text="changed"), origin=origin)

    def test_observed_candidates_must_come_from_the_trusted_origin(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = ProfilePaths(Path(directory) / "profile-a")
            memory = Memory(profile)
            now = datetime.now(timezone.utc)
            conv = memory.create_conversation(now)
            observed = Candidate(CandidateKind.LAST_OUTPUT, "turn-1", "previous answer",
                                 "local_conversation_history")
            snapshot = CandidateSnapshot("local", profile.root.name, now, (observed,))
            anonymous = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.TEXT)
            trusted = replace(anonymous, available_references=snapshot.references())
            request = trusted.create(uuid4().hex, now + timedelta(seconds=1), text="bunu açıkla")
            memory.record_request(conv, request, origin=trusted)
            context = build_context(memory, conv, request, origin=trusted, candidates=snapshot)
            self.assertEqual(context.available_references, (observed.reference(),))
            self.assertTrue(context.requires_user_question())
            self.assertEqual(context.resolve(observed.reference()).status, Resolution.RESOLVED)
            self.assertEqual(context.resolve(ContextReference("last_output", "invented")).status,
                             Resolution.AMBIGUOUS)
            with self.assertRaises(ValueError):
                build_context(memory, conv, request, origin=anonymous, candidates=snapshot)
            foreign = CandidateSnapshot("local", "other-profile", now, (observed,))
            with self.assertRaises(ValueError):
                build_context(memory, conv, request, origin=replace(trusted, profile_id="other-profile"),
                              candidates=foreign)
            explicit = replace(trusted, available_references=snapshot.references())
            selected = explicit.create(uuid4().hex, now + timedelta(seconds=2), text="öncekini açıkla",
                                       context=(observed.reference(),))
            memory.record_request(conv, selected, origin=explicit)
            resolved = build_context(memory, conv, selected, origin=explicit, candidates=snapshot)
            self.assertFalse(resolved.requires_user_question())
            # Selected now because the user stated it, not because history exists.
            self.assertEqual(resolved.selected_references, (observed.reference(),))
            unrelated = build_context(memory, conv, request, origin=trusted, candidates=snapshot)
            self.assertEqual(unrelated.selected_references, ())

    def test_trimmed_model_history_is_bounded_and_keeps_the_request_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = ProfilePaths(Path(directory) / "profile-a")
            memory = Memory(profile)
            now = datetime.now(timezone.utc)
            conv = memory.create_conversation(now)
            origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.TEXT)
            long_text = "k" * 900
            first = origin.create(uuid4().hex, now, text=long_text)
            memory.record_request(conv, first, origin=origin)
            memory.record_reply(conv, first.request_id, long_text, provider_id="groq",
                                model_id="m", created_at=now)
            current = origin.create(uuid4().hex, now + timedelta(seconds=1), text="kısa yeni istek")
            memory.record_request(conv, current, origin=origin)
            context = build_context(memory, conv, current, origin=origin, history_limit=1)
            turn, = context.model_history
            self.assertEqual(len(turn.request.text), SHORT_FIELD_LIMIT)
            self.assertEqual(len(turn.reply), SHORT_FIELD_LIMIT)
            self.assertEqual(context.request.text, "kısa yeni istek")
            self.assertEqual(context.request.context, ())
            # Stored history is not rewritten by the bounded view.
            self.assertEqual(memory.history(conv)[0].reply, long_text)
            # An open question only appears when it belongs to this conversation.
            memory.ask(conv, first.request_id, reference_kind="last_output", asked_at=now)
            reopened = build_context(memory, conv, current, origin=origin)
            self.assertIsNotNone(reopened.open_question)
            self.assertTrue(reopened.awaiting_answer)
            other = memory.create_conversation(now + timedelta(seconds=2))
            with self.assertRaises(ValueError):
                build_context(memory, other, current, origin=origin)


if __name__ == "__main__":
    unittest.main()
