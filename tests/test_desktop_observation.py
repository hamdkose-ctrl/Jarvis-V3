"""13.1 desktop identity and observation regressions (native reads simulated)."""

from pathlib import Path
import unittest
from unittest.mock import patch

from jarvis import windows_device as desktop


def observation(handle=101, pid=42, started=123456, thread=7, title="private"):
    return desktop.WindowObservation(
        desktop.Window(Path("C:/Apps/Test.exe"), pid, handle, started, thread),
        "TestWindow", title, 144, False)


class DesktopObservationTests(unittest.TestCase):
    def observe(self, handles, reads, foreground):
        with patch.object(desktop, "_enumerate_handles", return_value=handles), \
                patch.object(desktop, "_inspect_window", side_effect=reads), \
                patch.object(desktop, "_foreground_handle", side_effect=foreground):
            return desktop.WindowsDevice().observe_desktop()

    def test_stable_foreground_uses_process_identity_not_title(self):
        first = observation()
        changed_title = observation(title="another title")
        result = self.observe((101,), (first, changed_title), (101, 101))
        self.assertTrue(result.complete)
        self.assertEqual(result.foreground, first.identity)
        self.assertEqual(result.windows, (first,))
        self.assertNotIn("private", repr(result))

    def test_reused_pid_and_handle_rejected(self):
        first = observation()
        reused = observation(started=123457)
        result = self.observe((101,), (first, reused), (101, 101))
        self.assertFalse(result.complete)
        self.assertIsNone(result.foreground)

    def test_changed_foreground_is_not_guessed(self):
        result = self.observe((101, 102), (observation(), observation(handle=102)),
                              (101, 102))
        self.assertFalse(result.complete)
        self.assertIsNone(result.foreground)

    def test_inaccessible_window_is_not_silently_absent(self):
        result = self.observe((101, 102), (OSError("denied"), observation(handle=102)),
                              (101, 101))
        self.assertFalse(result.complete)
        self.assertIsNone(result.foreground)
        self.assertEqual(len(result.windows), 1)

    def test_missing_foreground_recheck_cannot_succeed(self):
        result = self.observe((101,), (observation(), None), (101, 101))
        self.assertFalse(result.complete)
        self.assertIsNone(result.foreground)

    def test_existing_browser_path_uses_same_native_identity(self):
        item = observation()
        with patch.object(desktop, "_inspect_window", return_value=item) as inspect:
            self.assertEqual(desktop._window(101), item.identity)
            inspect.assert_called_once_with(101, browser_only=True, details=False)

    def test_failed_enumeration_is_not_empty_desktop(self):
        with patch.object(desktop, "_foreground_handle", return_value=None), \
                patch.object(desktop, "_enumerate_handles", side_effect=OSError("failed")):
            with self.assertRaises(OSError):
                desktop.WindowsDevice().observe_desktop()


if __name__ == "__main__":
    unittest.main()
