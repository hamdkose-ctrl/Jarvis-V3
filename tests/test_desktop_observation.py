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
        result = self.observe((101,), (first, changed_title), (101, 101, 101))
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

    def test_focus_change_during_last_identity_read_is_rejected(self):
        item = observation()
        result = self.observe((101,), (item, item), (101, 101, 102))
        self.assertFalse(result.complete)
        self.assertIsNone(result.foreground)

    def test_missing_foreground_recheck_cannot_succeed(self):
        result = self.observe((101,), (observation(), None), (101, 101))
        self.assertFalse(result.complete)
        self.assertIsNone(result.foreground)

    def test_invalid_window_identity_never_calls_native_read(self):
        from dataclasses import replace
        item = observation().identity
        for invalid in (replace(item, pid=True), replace(item, handle=True),
                        replace(item, process_started=0), replace(item, thread_id=-1),
                        replace(item, path=Path("relative.exe"))):
            with self.subTest(invalid=invalid), \
                    patch.object(desktop, "_inspect_window") as inspect:
                with self.assertRaises(OSError):
                    desktop.WindowsDevice().observe_controls(invalid)
                with self.assertRaises(OSError):
                    desktop.WindowsDevice().observe_window_context(invalid)
                inspect.assert_not_called()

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


class ControlObservationTests(unittest.TestCase):
    def setUp(self):
        self.item = observation()
        self.window = self.item.identity
        self.row = {"runtime_id": [42, 101], "automation_id": "entry",
                    "name": "private name", "control_type": "ControlType.Edit",
                    "enabled": True, "offscreen": False, "password": False,
                    "patterns": ["value"]}

    def test_control_read_is_bound_to_same_window_and_metadata_is_private(self):
        payload = {"complete": True, "controls": [self.row]}
        with patch.object(desktop, "_inspect_window", return_value=self.item), \
                patch.object(desktop, "_uia_read", return_value=payload) as read:
            result = desktop.WindowsDevice().observe_controls(self.window)
        self.assertTrue(result.complete)
        self.assertEqual(result.controls[0].runtime_id, (42, 101))
        self.assertNotIn("private name", repr(result))
        read.assert_called_once_with(self.window)

    def test_stale_window_is_rejected_before_uia(self):
        with patch.object(desktop, "_inspect_window", return_value=observation(started=5)), \
                patch.object(desktop, "_uia_read") as read:
            with self.assertRaises(OSError):
                desktop.WindowsDevice().observe_controls(self.window)
            read.assert_not_called()

    def test_window_changed_during_read_is_rejected(self):
        with patch.object(desktop, "_inspect_window", side_effect=(
                self.item, observation(started=5))), \
                patch.object(desktop, "_uia_read", return_value={
                    "complete": True, "controls": [self.row]}):
            with self.assertRaises(OSError):
                desktop.WindowsDevice().observe_controls(self.window)

    def test_invalid_duplicate_and_password_metadata_rejected(self):
        for rows in ([self.row, self.row], [{**self.row, "runtime_id": [True]}],
                     [{**self.row, "password": True}],
                     [{**self.row, "patterns": ["unknown"]}]):
            with self.subTest(rows=rows), self.assertRaises(OSError):
                desktop._parse_controls(self.window, {"complete": True, "controls": rows})

    def test_native_uia_request_binds_process_lifetime(self):
        import json
        import subprocess
        payload = '{"complete":true,"controls":[]}'
        with patch.object(desktop, "_system_powershell", return_value=Path("powershell.exe")), \
                patch.object(desktop.subprocess, "run",
                             return_value=subprocess.CompletedProcess([], 0, payload, "")) as run:
            desktop._uia_read(self.window)
        request = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(request, {"handle": self.window.handle, "pid": self.window.pid,
                                  "process_started": self.window.process_started})

    def test_partial_control_tree_is_explicit(self):
        result = desktop._parse_controls(self.window, {
            "complete": False, "controls": [self.row]})
        self.assertFalse(result.complete)


class ControlStateTests(unittest.TestCase):
    def setUp(self):
        self.item = observation()
        self.window = self.item.identity
        self.root = {"runtime_id": [42, 1], "automation_id": "",
                     "name": "root", "control_type": "ControlType.Window",
                     "enabled": True, "offscreen": False, "password": False,
                     "patterns": []}
        self.row = {"runtime_id": [42, 101], "automation_id": "entry",
                    "name": "private name", "control_type": "ControlType.Edit",
                    "enabled": True, "offscreen": False, "password": False,
                    "patterns": ["value", "select"]}
        self.tree = desktop._parse_controls(self.window, self.payload())
        self.target = desktop.select_control(self.tree, (42, 101))

    def payload(self, *, row=None, root=None, complete=True, state=None):
        return {"complete": complete,
                "controls": [self.root if root is None else root,
                             self.row if row is None else row],
                "state": state}

    def observe(self, payload, pattern="value", windows=None):
        with patch.object(desktop, "_inspect_window",
                          side_effect=windows or (self.item, self.item)), \
                patch.object(desktop, "_uia_read", return_value=payload) as read:
            result = desktop.WindowsDevice().observe_control_state(self.target, pattern)
            read.assert_called_once_with(self.window, target=self.target, pattern=pattern)
        return result

    def test_empty_and_unicode_value_are_exact_not_truthiness(self):
        for text in ("", "İstanbul"):
            state = self.observe(self.payload(state={
                "value": text, "read_only": False, "selected": None}))
            self.assertTrue(desktop.value_verified(self.target, text, state))
            self.assertFalse(desktop.value_verified(self.target, text + " ", state))
            self.assertFalse(desktop.selection_verified(self.target, state))
            self.assertNotIn("private name", repr(state))

    def test_selection_requires_true_not_integer_or_false(self):
        for selected in (True, False):
            state = self.observe(self.payload(state={
                "value": None, "read_only": None, "selected": selected}), "select")
            self.assertEqual(desktop.selection_verified(self.target, state), selected)
        with self.assertRaises(OSError):
            self.observe(self.payload(state={
                "value": None, "read_only": None, "selected": 1}), "select")

    def test_state_from_another_control_cannot_verify(self):
        root = desktop.select_control(self.tree, (42, 1))
        self.assertFalse(desktop.value_verified(
            self.target, "x", desktop.ControlState(root, "x", False)))
        self.assertFalse(desktop.selection_verified(
            self.target, desktop.ControlState(root, selected=True)))
        with self.assertRaises(ValueError):
            desktop.ControlState(root, "x", False, True)

    def test_missing_duplicate_and_partial_selection_rejected(self):
        for tree, key in ((self.tree, (42, 999)),
                          (desktop.ControlTree(self.window, self.tree.controls, False), (42, 101)),
                          (desktop.ControlTree(self.window, self.tree.controls +
                                               (self.tree.controls[-1],), True), (42, 101))):
            with self.subTest(key=key), self.assertRaises(OSError):
                desktop.select_control(tree, key)

    def test_reused_id_wrong_root_or_changed_control_is_not_verified(self):
        state = {"value": "x", "read_only": False, "selected": None}
        for payload in (self.payload(root={**self.root, "runtime_id": [42, 2]}, state=state),
                        self.payload(row={**self.row, "automation_id": "different"}, state=state),
                        self.payload(row={**self.row, "name": "different"}, state=state),
                        self.payload(row={**self.row, "enabled": False}, state=state),
                        self.payload(row={**self.row, "offscreen": True}, state=state),
                        self.payload(row={**self.row, "patterns": []}, state=state),
                        self.payload(complete=False, state=state)):
            with self.subTest(payload=payload), self.assertRaises(OSError):
                self.observe(payload)

    def test_password_cannot_be_selected_even_if_pattern_exists(self):
        tree = desktop._parse_controls(self.window, self.payload(
            row={**self.row, "password": True, "name": "", "automation_id": ""}))
        with self.assertRaises(OSError):
            desktop.select_control(tree, (42, 101))

    def test_changed_window_after_state_read_is_not_verified(self):
        with self.assertRaises(OSError):
            self.observe(self.payload(state={
                "value": "x", "read_only": False, "selected": None}),
                windows=(self.item, observation(started=9)))

    def test_read_only_is_observed_but_not_permission(self):
        state = self.observe(self.payload(state={
            "value": "private content", "read_only": True, "selected": None}))
        self.assertTrue(state.read_only)
        self.assertNotIn("private content", repr(state))

    def test_unsupported_pattern_never_calls_native_adapter(self):
        with patch.object(desktop, "_uia_read") as read, self.assertRaises(OSError):
            desktop.WindowsDevice().observe_control_state(self.target, "invoke")
        read.assert_not_called()


class WindowContextTests(unittest.TestCase):
    def setUp(self):
        from dataclasses import replace
        self.replace = replace
        self.item = replace(observation(), physical_bounds=(-1200, 10, -100, 900))
        self.window = self.item.identity

    def observe(self, items=None, focus=(101, 101), ticks=(42, 42)):
        with patch.object(desktop, "_inspect_window", side_effect=items or (self.item, self.item)), \
                patch.object(desktop, "_foreground_handle", side_effect=focus), \
                patch.object(desktop, "_last_input_tick", side_effect=ticks):
            return desktop.WindowsDevice().observe_window_context(self.window)

    def test_stable_context_compares_physical_bounds_even_on_negative_monitor(self):
        before = self.observe()
        self.assertTrue(desktop.window_context_unchanged(before, self.observe()))
        self.assertEqual(before.window.physical_bounds, (-1200, 10, -100, 900))

    def test_focus_or_input_changes_during_read_rejected(self):
        with self.assertRaises(OSError):
            self.observe(focus=(101, 102))
        with self.assertRaises(OSError):
            self.observe(ticks=(42, 43))

    def test_geometry_dpi_and_window_identity_change_during_read_rejected(self):
        for changed in (self.replace(self.item, dpi=96),
                        self.replace(self.item, physical_bounds=(0, 0, 100, 100)),
                        self.replace(self.item, minimized=True),
                        observation(started=5)):
            with self.subTest(changed=changed), self.assertRaises(OSError):
                self.observe(items=(self.item, changed))

    def test_unknown_geometry_background_and_minimized_never_verify_context(self):
        for changed, focus in ((self.replace(self.item, physical_bounds=None), (101, 101)),
                               (self.replace(self.item, dpi=None), (101, 101)),
                               (self.replace(self.item, minimized=True), (101, 101)),
                               (self.item, (102, 102))):
            state = self.observe(items=(changed, changed), focus=focus)
            self.assertFalse(desktop.window_context_unchanged(state, state))

    def test_new_input_between_observations_is_not_same_context(self):
        before = self.observe()
        self.assertFalse(desktop.window_context_unchanged(before, self.observe(ticks=(43, 43))))


if __name__ == "__main__":
    unittest.main()
