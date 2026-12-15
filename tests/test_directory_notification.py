"""Native event invalidation and bounded cancellation; no automatic task launch."""
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest

from jarvis.file_changes import observe_folder
from jarvis.file_documents import FileObservationError
from jarvis.file_events import snapshot, reconcile, ChangeType
from jarvis.windows_file_notification import (
    DirectorySignal, WindowsDirectoryNotification, _completion_signal)


class DirectoryNotificationTests(unittest.TestCase):
    def test_overflow_is_rescan_not_fake_history(self):
        self.assertIs(_completion_signal(True, 0, 0), DirectorySignal.RESCAN)
        self.assertIs(_completion_signal(False, 1022, 0), DirectorySignal.RESCAN)
        self.assertIs(_completion_signal(True, 0, 64), DirectorySignal.CHANGED)
        with self.assertRaisesRegex(FileObservationError, "directory_notification_failed"):
            _completion_signal(False, 5, 0)

    @unittest.skipUnless(sys.platform == "win32", "real Windows directory notification")
    def test_windows_real_notification_and_timeout_drain(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            watched = observe_folder(root)
            before = snapshot(watched)
            with WindowsDirectoryNotification(watched) as source:
                (root / "new.txt").write_bytes(b"actual change")
                result = source.wait(5000)
                self.assertIn(result, (DirectorySignal.CHANGED, DirectorySignal.RESCAN))
            self.assertFalse(source._pending)
            after = snapshot(watched)
            self.assertEqual([(d.kind, d.after.path.name) for d in reconcile(before, after).changes],
                             [(ChangeType.ADDED, "new.txt")])
            with WindowsDirectoryNotification(watched) as idle:
                self.assertIs(idle.wait(30), DirectorySignal.TIMEOUT)
            self.assertFalse(idle._pending)
            self.assertIsNone(idle._directory)
            self.assertIsNone(idle._event)
            self.assertEqual(reconcile(after, snapshot(watched)).changes, ())
            # Cancel without waiting for a notification; handles must drain.
            with WindowsDirectoryNotification(watched) as cancelled:
                pass
            self.assertFalse(cancelled._pending)
            self.assertIsNone(cancelled._directory)
