"""Real SQLite files, isolated temporary profiles; no mock persistence."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from dataclasses import replace
from datetime import datetime, timezone, timedelta
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from uuid import uuid4

from jarvis.recall.memory import Memory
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

    def test_local_conversation_stays_local_after_reopen_and_remote_recall(self):
        private = self.memory.create_conversation(self.now, local_only=True)
        self.memory.record_request(private, self.request, origin=self.origin)
        ordinary = self.memory.create_conversation(self.now)
        public = self.origin.create(uuid4().hex, self.now + timedelta(seconds=1), text="özel örnek")
        self.memory.record_request(ordinary, public, origin=self.origin)
        private_fact = self.memory.set_knowledge("özel kayıt", "gizli", source=private, updated_at=self.now)
        private_turn_fact = self.memory.set_knowledge("özel satır", "gizli", source=self.request.request_id,
                                                      updated_at=self.now)
        public_fact = self.memory.set_knowledge("örnek bilgi", "açık", source=ordinary, updated_at=self.now)
        current = self.origin.create(uuid4().hex, self.now + timedelta(seconds=2), text="özel")
        self.memory.record_request(ordinary, current, origin=self.origin)
        # Persisted synthetic experience rows test the recall boundary, not Core evidence.
        with closing(sqlite3.connect(self.memory._path)) as db:
            for conv, request, feedback in ((private, self.request, "özel deneyim"),
                                             (ordinary, public, "açık deneyim")):
                db.execute("INSERT INTO experiences (attempt_id, goal_id, conversation_id, "
                           "execution_request_id, capability_id, useful, feedback, updated_at) "
                           "VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
                           (uuid4().hex, uuid4().hex, conv, request.request_id, "clock.read",
                            feedback, self.now.isoformat()))
            db.commit()
        reopened = Memory(self.profile)
        self.assertFalse(reopened.prepare_model_conversation(private, local_only=False))
        self.assertTrue(reopened.prepare_model_conversation(private, local_only=True))
        self.assertTrue(reopened.prepare_model_conversation(ordinary, local_only=False))
        local_facts, local_events, local_experiences = reopened.recall(ordinary, current, semantic_candidates=True)
        remote_facts, remote_events, remote_experiences = reopened.recall(
            ordinary, current, semantic_candidates=True, include_local_only=False)
        self.assertIn(self.request.request_id, {item.request.request_id for item in local_events})
        self.assertEqual({item.request.request_id for item in remote_events}, {public.request_id})
        self.assertIn(private_fact, local_facts)
        self.assertIn(private_turn_fact, local_facts)
        self.assertEqual(remote_facts, (public_fact,))
        self.assertEqual({item.conversation_id for item in local_experiences}, {private, ordinary})
        self.assertEqual({item.conversation_id for item in remote_experiences}, {ordinary})
        self.assertTrue(reopened.prepare_model_conversation(ordinary, local_only=True))
        self.assertFalse(Memory(self.profile).prepare_model_conversation(ordinary, local_only=False))
        with self.assertRaises(ValueError):
            reopened.prepare_model_conversation("f" * 32, local_only=False)

    def test_v8_migration_and_local_conversation_lock(self):
        conv = self.memory.create_conversation(self.now)
        self.memory.record_request(conv, self.request, origin=self.origin)
        with closing(sqlite3.connect(self.memory._path)) as db:
            db.execute("ALTER TABLE conversations DROP COLUMN local_only")
            db.execute("PRAGMA user_version=8")
            db.commit()
        reopened = Memory(self.profile)
        self.assertTrue(reopened.prepare_model_conversation(conv, local_only=False))
        self.assertEqual(reopened.history(conv)[0].request, self.request)
        self.assertTrue(reopened.prepare_model_conversation(conv, local_only=True))
        self.assertFalse(Memory(self.profile).prepare_model_conversation(conv, local_only=False))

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
            db.execute("DROP TABLE experiences")
            db.execute("DROP TABLE reply_sources")
            db.execute("DROP TABLE knowledge")
            db.execute("DROP TABLE questions")
            db.execute("ALTER TABLE scope DROP COLUMN preference_serial")
            db.execute("ALTER TABLE turns DROP COLUMN original_reply")
            db.execute("ALTER TABLE conversations DROP COLUMN local_only")
            db.execute("PRAGMA user_version = 1")
            db.commit()
        migrated = Memory(self.profile)
        self.assertIsNone(migrated.open_question(conv))
        self.assertEqual([turn.request for turn in migrated.history(conv)], [self.request])
        question = migrated.ask(conv, self.request.request_id, reference_kind="last_output", asked_at=self.now)
        reopened = Memory(self.profile)
        self.assertEqual(reopened.open_question(conv), question)
        answer = self.origin.create(uuid4().hex, self.now + timedelta(seconds=1), text="Açık yanıt")
        reopened.record_request(conv, answer, origin=self.origin)
        reopened.answer_question(conv, self.request.request_id, answered_by=answer.request_id)
        self.assertIsNone(Memory(self.profile).open_question(conv))
        with closing(sqlite3.connect(migrated._path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 9)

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
            db.execute("DROP TABLE experiences")
            db.execute("DROP TABLE reply_sources")
            db.execute("DROP TABLE knowledge")
            db.execute("ALTER TABLE scope DROP COLUMN preference_serial")
            db.execute("ALTER TABLE turns DROP COLUMN original_reply")
            db.execute("ALTER TABLE conversations DROP COLUMN local_only")
            db.execute("PRAGMA user_version = 2")
            db.commit()
        reopened = Memory(self.profile)
        self.assertEqual(reopened.knowledge(), ())
        self.assertEqual(reopened.preferences(), (preference,))
        self.assertEqual(reopened.history(conv)[0].request, self.request)
        with closing(sqlite3.connect(self.memory._path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 9)

    def test_recall_older_relevant_events_and_facts_and_forget_sources(self):
        old_conv = self.memory.create_conversation(self.now)
        original = self.origin.create(uuid4().hex, self.now, text="orkide bakım geçmişi")
        self.memory.record_request(old_conv, original, origin=self.origin)
        self.memory.record_reply(old_conv, original.request_id, "modelin uydurduğu bilgi",
                                 provider_id="p", model_id="m", created_at=self.now)
        fact = self.memory.set_knowledge("orkide", "haftalık kontrol", source=old_conv, updated_at=self.now)
        self.memory.set_knowledge("orkide sır", "token=very_private_test", source="secret", updated_at=self.now)
        self.memory.set_knowledge(" unrelated", "özel alakasız kayıt", source="other", updated_at=self.now)
        current_conv = self.memory.create_conversation(self.now)
        for i in range(25):
            item = self.origin.create(uuid4().hex, self.now + timedelta(seconds=i+1), text="farklı konu")
            self.memory.record_request(current_conv, item, origin=self.origin)
        current = self.origin.create(uuid4().hex, self.now + timedelta(seconds=30), text="orkide bakım")
        self.memory.record_request(current_conv, current, origin=self.origin)
        facts, events, experiences = Memory(self.profile).recall(current_conv, current)
        self.assertEqual(experiences, ())
        self.assertEqual(facts, (fact,))
        self.assertEqual([event.request for event in events], [original])
        self.assertIsNone(events[0].reply)
        self.assertNotIn("uydurduğu", repr(events))
        with self.assertRaises(ValueError):
            Memory(self.other).recall(current_conv, current)
        future = self.origin.create(uuid4().hex, self.now + timedelta(seconds=31), text="orkide bakım")
        self.memory.record_request(current_conv, future, origin=self.origin)
        self.assertEqual(self.memory.recall(current_conv, current), (facts, events, experiences))
        self.assertTrue(self.memory.forget_conversation(old_conv))
        self.memory.require_conversation(old_conv)  # Core identity remains accessible.
        self.assertEqual(self.memory.history(old_conv), ())
        self.assertEqual(self.memory.recall(current_conv, current), ((), (), ()))

    def test_correction_and_forget_clear_transitive_reply_provenance(self):
        a = self.memory.create_conversation(self.now)
        b = self.memory.create_conversation(self.now)
        old = self.origin.create(uuid4().hex, self.now, text="source text")
        self.memory.record_request(a, old, origin=self.origin)
        fact = self.memory.set_knowledge("plant", "old fact", source=a, updated_at=self.now)
        first = self.origin.create(uuid4().hex, self.now + timedelta(seconds=1), text="ask")
        second = self.origin.create(uuid4().hex, self.now + timedelta(seconds=3), text="follow up")
        for req in (first, second):
            self.memory.record_request(b, req, origin=self.origin)
        kwargs = dict(provider_id="p", model_id="m", created_at=self.now + timedelta(seconds=3))
        self.memory.record_reply(b, first.request_id, "old fact", **kwargs,
                                 memory_sources=(("knowledge", str(fact.version)), ("event", old.request_id)))
        self.memory.record_reply(b, second.request_id, "derived old fact", **kwargs,
                                 memory_sources=(("reply", first.request_id),))
        corrected = self.memory.set_knowledge("plant", "new fact", source=a,
                                            updated_at=self.now + timedelta(seconds=4),
                                            expected_version=fact.version)
        self.assertEqual([turn.reply for turn in self.memory.history(b)], [None, None])
        with self.assertRaises(ValueError):
            self.memory.record_reply(b, first.request_id, "old fact", **kwargs,
                                     memory_sources=(("knowledge", str(fact.version)),))
        self.memory.record_reply(b, first.request_id, "new fact",
                                 provider_id="p", model_id="m", created_at=self.now + timedelta(seconds=5),
                                 memory_sources=(("knowledge", str(corrected.version)), ("event", old.request_id)))
        self.assertTrue(self.memory.forget_conversation(a))
        self.assertEqual(self.memory.knowledge(), ())
        self.assertIsNone(self.memory.history(b)[0].reply)
        self.assertEqual(len(self.memory.history(b)), 2)

    def test_concurrent_forget_and_reply_cannot_restore_a_source(self):
        conv = self.memory.create_conversation(self.now)
        fact = self.memory.set_knowledge("renk", "turkuaz", source="kart", updated_at=self.now)
        self.memory.record_request(conv, self.request, origin=self.origin)
        other = Memory(self.other).set_knowledge("renk", "mor", source="kart", updated_at=self.now)
        barrier = Barrier(2, timeout=5)

        def write():
            barrier.wait()
            try:
                Memory(self.profile).record_reply(
                    conv, self.request.request_id, "turkuaz", provider_id="p", model_id="m",
                    created_at=self.now, memory_sources=(("knowledge", str(fact.version)),))
            except ValueError as error:
                self.assertIn("no longer exists", str(error))

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(write)
            barrier.wait()
            self.assertEqual(self.memory.delete_knowledge_source("kart"), 1)
            future.result(timeout=10)
        reopened = Memory(self.profile)
        self.assertEqual(reopened.knowledge(), ())
        self.assertIsNone(reopened.history(conv)[0].reply)
        self.assertEqual(Memory(self.other).knowledge(), (other,))

    def test_private_derivatives_do_not_reenter_unconsented_history(self):
        conv = self.memory.create_conversation(self.now)
        fact = self.memory.set_knowledge("renk", "turkuaz", source="kart", updated_at=self.now)
        source = ("knowledge", str(fact.version))
        for n in range(3):
            when = self.now + timedelta(seconds=n)
            req = self.origin.create(uuid4().hex, when, text="Nasıldı?")
            self.memory.record_request(conv, req, origin=self.origin)
            if n < 2:
                self.memory.record_reply(conv, req.request_id, "turkuaz", provider_id="p",
                                         model_id="m", created_at=when, memory_sources=(source,))
                source = ("reply", req.request_id)
        from jarvis.recall.context import build_context
        reopened = Memory(self.profile)
        hidden = build_context(reopened, conv, req, origin=self.origin, observe_outputs=True)
        self.assertEqual([turn.reply for turn in hidden.model_history], [None, None])
        self.assertFalse(hidden.available_references)
        visible = build_context(reopened, conv, req, origin=self.origin, include_recall=True)
        self.assertEqual([turn.reply for turn in visible.model_history], [None, None])
        self.assertIn(fact, visible.recalled_knowledge)

    def test_preference_recreation_rejects_old_snapshot(self):
        from jarvis.recall.context import build_context
        from jarvis.brain import prompt_memory_sources
        conv = self.memory.create_conversation(self.now)
        self.memory.set_preference("biçim", "kısa", updated_at=self.now)
        self.memory.record_request(conv, self.request, origin=self.origin)
        old = build_context(self.memory, conv, self.request, origin=self.origin)
        self.assertTrue(self.memory.delete_preference("biçim"))
        self.memory.set_preference("biçim", "uzun", updated_at=self.now)
        with self.assertRaises(ValueError):
            self.memory.record_reply(conv, self.request.request_id, "kısa", provider_id="p",
                model_id="m", created_at=self.now,
                memory_sources=prompt_memory_sources(old))

    def test_forgetting_preference_removes_replies_across_revisions(self):
        from jarvis.brain import prompt_memory_sources
        from jarvis.recall.context import build_context
        conv = self.memory.create_conversation(self.now)
        for n, value in enumerate(("a", "b")):
            when = self.now + timedelta(seconds=n)
            self.memory.set_preference("tone:color", value, updated_at=when)
            req = self.origin.create(uuid4().hex, when, text="Cevap ver")
            self.memory.record_request(conv, req, origin=self.origin)
            ctx = build_context(self.memory, conv, req, origin=self.origin)
            self.memory.record_reply(conv, req.request_id, value, provider_id="p", model_id="m",
                                     created_at=when, memory_sources=prompt_memory_sources(ctx))
        self.assertTrue(Memory(self.profile).delete_preference("tone:color"))
        self.assertEqual([turn.reply for turn in self.memory.history(conv)], [None, None])

    def test_dotted_turkish_i_reaches_bounded_memory_candidates(self):
        conv = self.memory.create_conversation(self.now)
        fact = self.memory.set_knowledge("İstanbul", "kayıt", source="kent", updated_at=self.now)
        for n in range(15):
            self.memory.set_knowledge("özellik " + str(n), "ilgili olmayan", source="fixture",
                                      updated_at=self.now + timedelta(seconds=n + 1))
        request = self.origin.create(uuid4().hex, self.now + timedelta(minutes=1), text="istanbul")
        self.memory.record_request(conv, request, origin=self.origin)
        knowledge, _, _ = self.memory.recall(conv, request, limit=12, semantic_candidates=True)
        self.assertIn(fact, knowledge)

    def test_v3_migration_preserves_knowledge(self):
        fact = self.memory.set_knowledge("plant", "value", source="source", updated_at=self.now)
        with closing(sqlite3.connect(self.memory._path)) as db:
            db.execute("DROP TABLE experiences")
            db.execute("DROP TABLE reply_sources")
            db.execute("ALTER TABLE scope DROP COLUMN preference_serial")
            db.execute("ALTER TABLE turns DROP COLUMN original_reply")
            db.execute("ALTER TABLE conversations DROP COLUMN local_only")
            db.execute("PRAGMA user_version = 3")
            db.commit()
        self.assertEqual(Memory(self.profile).knowledge(), (fact,))
        with closing(sqlite3.connect(self.memory._path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 9)

    def test_original_reply_keeps_its_own_source_and_loses_removed_derivatives(self):
        from jarvis.recall.memory import OriginalReply

        conv = self.memory.create_conversation(self.now)
        self.memory.record_request(conv, self.request, origin=self.origin)
        style = self.memory.set_preference("style", "brief", updated_at=self.now)
        fact = self.memory.set_knowledge("color", "turquoise", source="synthetic", updated_at=self.now)
        base = ("preference", f"{style.version}:{style.key}")
        recall = ("knowledge", str(fact.version))
        original = OriginalReply("original", "p", "m", (base,))
        self.memory.record_reply(conv, self.request.request_id, "enriched", provider_id="other",
                                 model_id="other", created_at=self.now, memory_sources=(base, recall),
                                 original=original)
        next_at = self.now + timedelta(seconds=1)
        later = self.origin.create(uuid4().hex, next_at, text="later")
        self.memory.record_request(conv, later, origin=self.origin)
        self.memory.record_reply(conv, later.request_id, "derivative", provider_id="p", model_id="m",
                                 created_at=next_at, memory_sources=(("reply", self.request.request_id),))

        self.assertTrue(self.memory.delete_knowledge(fact.key, expected_version=fact.version))
        first, second = Memory(self.profile).history(conv)
        self.assertEqual((first.reply, first.reply_provider, first.reply_model), ("original", "p", "m"))
        self.assertIsNone(second.reply)
        self.assertTrue(self.memory.delete_preference(style.key))
        self.assertIsNone(Memory(self.profile).history(conv)[0].reply)

    def test_v4_migration_preserves_reply_provenance(self):
        conv = self.memory.create_conversation(self.now)
        first = self.origin.create(uuid4().hex, self.now, text="first")
        self.memory.record_request(conv, first, origin=self.origin)
        fact = self.memory.set_knowledge("plant", "value", source=conv, updated_at=self.now)
        self.memory.record_reply(conv, first.request_id, "derived", provider_id="p", model_id="m",
                                 created_at=self.now, memory_sources=(("knowledge", str(fact.version)),))
        with closing(sqlite3.connect(self.memory._path)) as db:
            db.execute("DROP TABLE experiences")
            db.execute("DROP INDEX reply_sources_origin")
            db.execute("ALTER TABLE reply_sources RENAME TO newer")
            db.execute("""CREATE TABLE reply_sources (
                request_id TEXT NOT NULL REFERENCES turns(request_id) ON DELETE CASCADE,
                kind TEXT NOT NULL CHECK(kind IN ('knowledge','event','preference')),
                source_id TEXT NOT NULL, PRIMARY KEY(request_id, kind, source_id))""")
            db.execute("INSERT INTO reply_sources SELECT request_id, kind, source_id FROM newer")
            db.execute("DROP TABLE newer")
            db.execute("CREATE INDEX reply_sources_origin ON reply_sources(kind, source_id)")
            db.execute("ALTER TABLE scope DROP COLUMN preference_serial")
            db.execute("ALTER TABLE turns DROP COLUMN original_reply")
            db.execute("ALTER TABLE conversations DROP COLUMN local_only")
            db.execute("PRAGMA user_version=4")
            db.commit()
        reopened = Memory(self.profile)
        self.assertEqual(reopened.history(conv)[0].reply, "derived")
        self.assertEqual(reopened.experiences(), ())
        self.assertTrue(reopened.delete_knowledge(fact.key, expected_version=fact.version))
        self.assertIsNone(reopened.history(conv)[0].reply)

    def test_preference_edit_preserves_history_and_future_data_is_not_context(self):
        conv = self.memory.create_conversation(self.now)
        first = self.origin.create(uuid4().hex, self.now, text="first")
        current = self.origin.create(uuid4().hex, self.now + timedelta(seconds=1), text="current")
        for req in (first, current):
            self.memory.record_request(conv, req, origin=self.origin)
        self.memory.set_preference("length", "old", updated_at=self.now)
        self.memory.record_reply(conv, first.request_id, "first answer", provider_id="p", model_id="m",
            created_at=self.now + timedelta(seconds=2), memory_sources=(("preference", "1:length"),))
        self.memory.set_preference("length", "new", updated_at=self.now + timedelta(seconds=3))
        self.assertEqual(self.memory.history(conv)[0].reply, "first answer")
        history, prefs, *_ = self.memory.context_data(conv, current, question_limit=6)
        self.assertIsNone(history[0].reply)
        self.assertEqual(prefs, ())
        self.assertTrue(self.memory.delete_preference("length"))
        self.assertIsNone(self.memory.history(conv)[0].reply)

    def test_forget_conversation_removes_knowledge_linked_to_exact_turn(self):
        conv = self.memory.create_conversation(self.now)
        self.memory.record_request(conv, self.request, origin=self.origin)
        self.memory.set_knowledge("derived", "private", source=self.request.request_id, updated_at=self.now)
        independent = self.memory.set_knowledge("independent", "kept", source="independent",
                                                updated_at=self.now)
        self.assertTrue(self.memory.forget_conversation(conv))
        self.assertEqual(self.memory.knowledge(), (independent,))

    def test_forget_only_follows_visible_reply_dependency_not_user_event(self):
        conv = self.memory.create_conversation(self.now)
        fact = self.memory.set_knowledge("plant", "private", source="source", updated_at=self.now)
        first = self.origin.create(uuid4().hex, self.now, text="ordinary user statement")
        second = self.origin.create(uuid4().hex, self.now + timedelta(seconds=1), text="ask about statement")
        third = self.origin.create(uuid4().hex, self.now + timedelta(seconds=2), text="ask about answer")
        for req in (first, second, third):
            self.memory.record_request(conv, req, origin=self.origin)
        self.memory.record_reply(conv, first.request_id, "private", provider_id="p", model_id="m",
            created_at=self.now, memory_sources=(("knowledge", str(fact.version)),))
        self.memory.record_reply(conv, second.request_id, "independent", provider_id="p", model_id="m",
            created_at=second.created_at, memory_sources=(("event", first.request_id),))
        self.memory.record_reply(conv, third.request_id, "derived", provider_id="p", model_id="m",
            created_at=third.created_at, memory_sources=(("reply", first.request_id),))
        self.assertTrue(self.memory.delete_knowledge(fact.key, expected_version=fact.version))
        self.assertEqual([t.reply for t in self.memory.history(conv)], [None, "independent", None])

    def test_foreign_database_and_unknown_schema_fail_without_overwrite(self):
        self.memory.create_conversation(self.now)
        self.other.data_dir.mkdir(parents=True)
        shutil.copyfile(self.profile.data_dir / "memory.sqlite3", self.other.data_dir / "memory.sqlite3")
        with self.assertRaises(ValueError):
            Memory(self.other).conversations()
        path = self.profile.data_dir / "memory.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            db.execute("ALTER TABLE scope DROP COLUMN preference_serial")
            db.execute("ALTER TABLE turns DROP COLUMN original_reply")
            db.execute("PRAGMA user_version=99")
        with self.assertRaises(ValueError):
            self.memory.conversations()
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 99)
