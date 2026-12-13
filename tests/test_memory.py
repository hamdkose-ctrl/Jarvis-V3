"""Real SQLite files, isolated temporary profiles; no mock persistence."""

from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone, timedelta
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from uuid import uuid4

from jarvis.memory import Memory
from jarvis.paths import ProfilePaths
from jarvis.request import ContextReference, RequestOrigin, RequestSource


class MemoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.profile = ProfilePaths(Path(directory.name) / "profile-a")
        self.other = ProfilePaths(Path(directory.name) / "profile-b")
        self.memory = Memory(self.profile)
        self.now = datetime.now(timezone.utc)
        self.ref = ContextReference("file", "private-reference")
        self.origin = RequestOrigin(uuid4().hex, "local", self.profile.root.name,
                                    RequestSource.TEXT, (self.ref,))
        self.request = self.origin.create(uuid4().hex, self.now, text="özel istek", context=(self.ref,))

    def test_conversation_survives_reopen_and_deduplicates_exact_request(self):
        self.assertFalse(self.profile.root.exists())
        conv = self.memory.create_conversation(self.now)
        self.memory.record_request(conv, self.request, origin=self.origin)
        self.memory.record_request(conv, self.request, origin=self.origin)
        self.memory.record_reply(conv, self.request.request_id, "özel cevap",
                                 provider_id="groq", model_id="test-model", created_at=self.now)
        reopened = Memory(self.profile)
        self.assertEqual(reopened.conversations(), (conv,))
        turn, = reopened.history(conv)
        self.assertEqual(turn.request, self.request)
        self.assertEqual(turn.reply, "özel cevap")
        self.assertEqual(turn.reply_provider, "groq")
        self.assertNotIn("özel", repr(turn))
        self.assertNotIn("private-reference", repr(turn))
        other_origin = replace(self.origin, session_id=uuid4().hex)
        next_request = other_origin.create(uuid4().hex, self.now + timedelta(seconds=1), text="devam")
        reopened.record_request(conv, next_request, origin=other_origin)
        self.assertEqual(reopened.history(conv, limit=1)[0].request, next_request)
        self.assertIsNone(reopened.history(conv, limit=1)[0].reply)
        with closing(sqlite3.connect(self.profile.data_dir / "memory.sqlite3")) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "delete")

    def test_wrong_scope_unknown_reference_and_conflicting_reply_rejected(self):
        conv = self.memory.create_conversation(self.now)
        other = Memory(self.other)
        other_conv = other.create_conversation(self.now)
        with self.assertRaises(ValueError):
            other.record_request(other_conv, self.request, origin=self.origin)
        with self.assertRaises(ValueError):
            other.history(conv)
        with self.assertRaises(ValueError):
            self.memory.record_request(conv, self.request, origin=replace(self.origin, available_references=()))
        self.memory.record_request(conv, self.request, origin=self.origin)
        with self.assertRaises(ValueError):
            self.memory.record_request(conv, replace(self.request, text="changed"), origin=self.origin)
        another = self.memory.create_conversation(self.now)
        with self.assertRaises(ValueError):
            self.memory.record_request(another, self.request, origin=self.origin)
        with self.assertRaises(ValueError):
            self.memory.record_reply(another, self.request.request_id, "fake",
                                     provider_id="groq", model_id="m", created_at=self.now)
        self.memory.record_reply(conv, self.request.request_id, "real",
                                 provider_id="groq", model_id="m", created_at=self.now)
        with self.assertRaises(ValueError):
            self.memory.record_reply(conv, self.request.request_id, "changed",
                                     provider_id="groq", model_id="m", created_at=self.now)
        self.assertEqual(self.memory.history(conv)[0].reply, "real")

    def test_open_question_waits_until_exact_explicit_answer_and_survives_reopen(self):
        conv = self.memory.create_conversation(self.now)
        self.memory.record_request(conv, self.request, origin=self.origin)
        question = self.memory.ask(conv, self.request.request_id, reference_kind="last_output",
                                   asked_at=self.now)
        self.assertIsNone(question.answered_by)
        self.assertEqual(self.memory.ask(conv, self.request.request_id,
                                         reference_kind="last_output", asked_at=self.now), question)
        with self.assertRaises(ValueError):
            self.memory.ask(conv, self.request.request_id, reference_kind="person", asked_at=self.now)
        reopened = Memory(self.profile)
        self.assertEqual(reopened.open_question(conv), question)
        # An unrelated later request must not close the pending question.
        later = RequestOrigin(self.origin.session_id, "local", self.profile.root.name,
                              RequestSource.TEXT, (self.ref,)).create(
            uuid4().hex, self.now + timedelta(seconds=1), text="ilgisiz yeni istek", context=(self.ref,))
        reopened.record_request(conv, later, origin=replace(self.origin, available_references=(self.ref,)))
        self.assertEqual(reopened.open_question(conv), question)
        with self.assertRaises(ValueError):
            reopened.answer_question(conv, "f" * 32, answered_by=later.request_id)
        reopened.answer_question(conv, self.request.request_id, answered_by=later.request_id)
        self.assertIsNone(reopened.open_question(conv))
        with self.assertRaises(ValueError):
            reopened.answer_question(conv, self.request.request_id, answered_by=later.request_id)

    def test_v1_database_is_migrated_without_losing_turns(self):
        conv = self.memory.create_conversation(self.now)
        self.memory.record_request(conv, self.request, origin=self.origin)
        with closing(sqlite3.connect(self.memory._path)) as db:
            db.execute("DROP TABLE knowledge")
            db.execute("DROP TABLE questions")
            db.execute("PRAGMA user_version = 1")
            db.commit()
        migrated = Memory(self.profile)
        self.assertIsNone(migrated.open_question(conv))
        self.assertEqual([turn.request for turn in migrated.history(conv)], [self.request])
        with closing(sqlite3.connect(migrated._path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)

    def test_explicit_preference_update_delete_and_profile_isolation(self):
        first = self.memory.set_preference("yanıt_uzunluğu", "kısa", updated_at=self.now)
        self.assertEqual(first.version, 1)
        self.assertNotIn("kısa", repr(first))
        reopened = Memory(self.profile)
        self.assertEqual(reopened.preferences(), (first,))
        second = reopened.set_preference(first.key, "ayrıntılı", updated_at=self.now)
        self.assertEqual(second.version, 2)
        self.assertEqual(self.memory.preferences(), (second,))
        self.assertEqual(Memory(self.other).preferences(), ())
        self.assertTrue(reopened.delete_preference(first.key))
        self.assertFalse(reopened.delete_preference(first.key))
        self.assertEqual(Memory(self.profile).preferences(), ())

    def test_sourced_knowledge_correction_deletion_and_profile_isolation(self):
        first = self.memory.set_knowledge("plant", "wrong", source="source-a", updated_at=self.now)
        reopened = Memory(self.profile)
        self.assertEqual(reopened.knowledge(), (first,))
        self.assertEqual(Memory(self.other).knowledge(), ())
        self.assertNotIn("wrong", repr(first))
        with self.assertRaises(ValueError):
            reopened.set_knowledge("plant", "new", source="source-b", updated_at=self.now)
        corrected = reopened.set_knowledge("plant", "new", source="source-b", updated_at=self.now,
                                           expected_version=first.version)
        self.assertGreater(corrected.version, first.version)
        self.assertEqual(reopened.knowledge(), (corrected,))
        self.assertFalse(reopened.delete_knowledge("plant", expected_version=first.version))
        self.assertEqual(reopened.delete_knowledge_source("source-a"), 0)
        self.assertEqual(reopened.delete_knowledge_source("source-b"), 1)
        self.assertEqual(Memory(self.profile).knowledge(), ())
        fresh = reopened.set_knowledge("plant", "other", source="source-c", updated_at=self.now)
        self.assertGreater(fresh.version, corrected.version)
        self.assertFalse(reopened.delete_knowledge("plant", expected_version=corrected.version))
        self.assertTrue(reopened.delete_knowledge("plant", expected_version=fresh.version))

    def test_v2_migration_preserves_existing_preference_and_history(self):
        conv = self.memory.create_conversation(self.now)
        self.memory.record_request(conv, self.request, origin=self.origin)
        preference = self.memory.set_preference("length", "short", updated_at=self.now)
        with closing(sqlite3.connect(self.memory._path)) as db:
            db.execute("DROP TABLE knowledge")
            db.execute("PRAGMA user_version = 2")
            db.commit()
        reopened = Memory(self.profile)
        self.assertEqual(reopened.knowledge(), ())
        self.assertEqual(reopened.preferences(), (preference,))
        self.assertEqual(reopened.history(conv)[0].request, self.request)
        with closing(sqlite3.connect(self.memory._path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)

    def test_foreign_database_and_unknown_schema_fail_without_overwrite(self):
        self.memory.create_conversation(self.now)
        self.other.data_dir.mkdir(parents=True)
        shutil.copyfile(self.profile.data_dir / "memory.sqlite3", self.other.data_dir / "memory.sqlite3")
        with self.assertRaises(ValueError):
            Memory(self.other).conversations()
        path = self.profile.data_dir / "memory.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA user_version=99")
        with self.assertRaises(ValueError):
            self.memory.conversations()
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 99)
