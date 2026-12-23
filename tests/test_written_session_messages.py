"""Characterize unchanged written-session wording before rearranging its internals."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
import json
import sys

from jarvis.__main__ import text_session
from jarvis.recall.memory import Memory
from jarvis.paths import ProfilePaths
from jarvis.providers.provider import ModelAccess, ModelRoute, ProviderError, ProviderProblem


@skipUnless(sys.platform == "win32", "Real Windows written session")
class WrittenSessionMessages(TestCase):
    def test_empty_input_without_model_keeps_exact_open_and_close_messages(self):
        with TemporaryDirectory() as root, patch("sys.stdin", StringIO("")), redirect_stdout(StringIO()) as text:
            self.assertEqual(text_session(ProfilePaths(Path(root)), 0, hub=None), 0)
        self.assertEqual(text.getvalue().splitlines(), [
            "JARVIS: Yazılı giriş açık. Model seçilmedi. Kesin saat, tarih ve ses komutları etkin.",
            "JARVIS: Kapatıldı.",
        ])

    def test_provider_retry_notice_does_not_end_written_session(self):
        route = ModelRoute("test", "test", ModelAccess.FREE_REMOTE)
        error = ProviderError(ProviderProblem.RATE_LIMITED, retry_after=7)
        with (TemporaryDirectory() as root, patch("sys.stdin", StringIO("Bir sohbet cümlesi\nSaat kaç?\n")),
              patch("jarvis.__main__.brain_decide", side_effect=error) as decide,
              redirect_stdout(StringIO()) as text):
            profile = ProfilePaths(Path(root))
            self.assertEqual(text_session(profile, 0, hub=None, route=route), 0)
            memory = Memory(profile)
            conversation, = memory.conversations()
            failed, observed = memory.history(conversation)
            self.assertIsNone(failed.reply)
            self.assertTrue(observed.reply.startswith("Yapıldı: clock.read;"))
        decide.assert_called_once()
        lines = text.getvalue().splitlines()
        failure = "JARVIS: Model yanıtı alınamadı (" + error.problem.value + "). Yaklaşık 7 saniye sonra tekrar denenebilir."
        self.assertIn(failure, lines)
        self.assertRegex(lines[lines.index(failure) + 1], r"^JARVIS: Yapıldı: clock\.read; gözlenen=\d\d:\d\d:\d\d$")
        self.assertEqual(lines[-1], "JARVIS: Kapatıldı.")



    def test_interrupt_while_waiting_for_model_records_cancel_and_closes(self):
        route = ModelRoute("test", "test", ModelAccess.FREE_REMOTE)
        with (TemporaryDirectory() as root, patch("sys.stdin", StringIO("Bir sohbet cümlesi\n")),
              patch("jarvis.__main__.brain_decide", side_effect=KeyboardInterrupt) as decide,
              patch("jarvis.__main__.SchedulerSession") as scheduler,
              redirect_stdout(StringIO()) as text):
            profile = ProfilePaths(Path(root))
            self.assertEqual(text_session(profile, 0, hub=None, route=route), 130)
            events = [json.loads(line) for line in
                      (profile.log_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual([(event["event"], event["status"]) for event in events[-2:]],
                             [("model.cancelled", "cancelled"), ("application.stopped", "cancelled")])
            memory = Memory(profile)
            conversation, = memory.conversations()
            turn, = memory.history(conversation)
            self.assertIsNone(turn.reply)
        decide.assert_called_once()
        scheduler.return_value.close.assert_called_once_with()
        self.assertEqual(text.getvalue().splitlines()[-1], "JARVIS: Kapatıldı.")
