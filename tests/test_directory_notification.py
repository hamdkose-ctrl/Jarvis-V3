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

    @unittest.skipUnless(sys.platform == "win32", "Windows native folder cancellation")
    def test_closed_owner_drains_the_only_pending_notification(self):
        with TemporaryDirectory() as folder:
            watched = observe_folder(Path(folder).resolve())
            checks = iter((False, True))
            with self.assertRaisesRegex(FileObservationError, "watch_cancelled"):
                with WindowsDirectoryNotification(watched) as source:
                    source.wait(5000, cancelled=lambda: next(checks))
            self.assertFalse(source._pending)
            self.assertIsNone(source._event)
            self.assertIsNone(source._directory)

    def test_snapshot_refuses_over_budget_without_partial_result(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            watched = observe_folder(root)
            for index in range(2):
                (root / str(index)).write_bytes(b"test")
            self.assertEqual(len(snapshot(watched, max_entries=2).files), 2)
            for bypass in (None, True, 0, 10000):
                with self.assertRaisesRegex(FileObservationError, "invalid_inventory_limit"):
                    snapshot(watched, max_entries=bypass)
            (root / "extra").mkdir()
            with self.assertRaisesRegex(FileObservationError, "inventory_limit_exceeded"):
                snapshot(watched, max_entries=2)

    @unittest.skipUnless(sys.platform == "win32", "real Windows directory notification")
    def test_windows_burst_reconciles_same_name_replacement_once(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            watched_dir, outside = root / "watched", root / "outside"
            watched_dir.mkdir()
            outside.mkdir()
            path = watched_dir / "report.txt"
            path.write_bytes(b"identical bytes")
            watched = observe_folder(watched_dir)
            with WindowsDirectoryNotification(watched) as source:
                baseline = snapshot(watched)
                path.rename(outside / "original.txt")
                path.write_bytes(b"identical bytes")
                self.assertIn(source.wait(5000), (DirectorySignal.CHANGED, DirectorySignal.RESCAN))
                with self.assertRaisesRegex(FileObservationError, "notification_not_pending"):
                    source.wait(0)
            current = snapshot(watched)
            changes = reconcile(baseline, current).changes
            self.assertEqual([(d.kind, d.after.path.name) for d in changes],
                             [(ChangeType.REPLACED, "report.txt")])
            self.assertNotEqual(changes[0].before.inode, changes[0].after.inode)
            self.assertEqual(reconcile(current, snapshot(watched)).changes, ())
            self.assertEqual((outside / "original.txt").read_bytes(), path.read_bytes())
