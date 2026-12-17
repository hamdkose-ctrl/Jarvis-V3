"""13.1 desktop identity and observation regressions (native reads simulated)."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from jarvis import windows_device as desktop


def observation(handle=101, pid=42, started=123456, thread=7, title="private"):
    return desktop.WindowObservation(
        desktop.Window(Path("C:/Apps/Test.exe"), pid, handle, started, thread),
        "TestWindow", title, 144, False)


def _native_foreground_guard():
    return "$calculatorApply=$false\nfunction ForegroundIsCurrent {" + desktop._UIA_READ.split(
        "function ForegroundIsCurrent {", 1)[1].split("function ControlIsCurrent", 1)[0]


class DesktopObservationTests(unittest.TestCase):
    def observe(self, handles, reads, foreground):
        with patch.object(desktop, "_enumerate_handles", return_value=handles), \
                patch.object(desktop, "_inspect_window", side_effect=reads), \
                patch.object(desktop, "_foreground_handle", side_effect=foreground):
            return desktop.WindowsDevice().observe_desktop()

    @unittest.skipUnless(sys.platform == "win32", "Windows named desktop reservation")
    def test_desktop_effect_reservation_covers_threads_until_exit(self):
        from concurrent.futures import ThreadPoolExecutor

        def try_effect():
            with desktop.desktop_effect_reservation() as acquired:
                return acquired

        with ThreadPoolExecutor(max_workers=1) as other:
            with desktop.desktop_effect_reservation() as acquired:
                self.assertTrue(acquired)
                self.assertFalse(other.submit(try_effect).result(timeout=3))
            self.assertTrue(other.submit(try_effect).result(timeout=3))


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
                inspect.assert_not_called()

    def test_existing_browser_path_uses_same_native_identity(self):
        item = observation()
        with patch.object(desktop, "_inspect_window", return_value=item) as inspect:
            self.assertEqual(desktop._window(101), item.identity)
            inspect.assert_called_once_with(101, browser_only=True, details=False)

    def test_packaged_foreground_checks_app_identity_twice_without_using_title(self):
        from dataclasses import replace
        notepad = "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"
        first = observation(title="Not Defteri")
        item = replace(first, application_model_id=notepad)
        variants = (
            (item, item, (101, 101), True),
            (first, first, (101, 101), False),
            (item, replace(item, application_model_id=None), (101, 101), False),
            (item, replace(item, identity=observation(started=5).identity), (101, 101), False),
            (item, item, (101, 102), False),
        )
        for initial, current, focus, accepted in variants:
            with self.subTest(accepted=accepted, focus=focus), \
                    patch.object(desktop, "_foreground_handle", side_effect=focus), \
                    patch.object(desktop, "_inspect_window", side_effect=(initial, current)):
                try:
                    proved = desktop.WindowsDevice().verify_packaged_foreground("notepad")
                except OSError:
                    proved = False
                self.assertEqual(proved, accepted)
        self.assertNotIn(notepad, repr(item))

    def test_hosted_calculator_read_requires_one_stable_packaged_child(self):
        from dataclasses import replace
        system = Path("C:/Windows/System32")
        model = desktop.PACKAGED_APPLICATIONS["calculator"]
        frame = replace(observation(), class_name="ApplicationFrameWindow",
                        identity=replace(observation().identity, path=system / "ApplicationFrameHost.exe"))
        child = replace(observation(handle=202, pid=84), class_name="Windows.UI.Core.CoreWindow",
                        application_model_id=model)
        variants = (
            (frame, child, child, (202,), (101, 101), True),
            (frame, child, child, (), (101, 101), False),
            (frame, child, child, (202, 203), (101, 101), False),
            (frame, replace(child, application_model_id=None), child, (202,), (101, 101), False),
            (frame, child, replace(child, identity=replace(child.identity, process_started=5)),
             (202,), (101, 101), False),
            (frame, child, child, (202,), (101, 102), False),
            (replace(frame, identity=replace(frame.identity, path=Path("C:/Other/ApplicationFrameHost.exe"))),
             child, child, (202,), (101, 101), False),
            (frame, replace(child, identity=replace(child.identity, pid=frame.identity.pid)),
             child, (202,), (101, 101), False),
        )
        for i, (top, first, current, children, focus, accepted) in enumerate(variants):
            def inspect(handle, **kwargs):
                return top if handle == 101 else next(reads)

            reads = iter((first, current))
            with self.subTest(case=i), \
                    patch.object(desktop, "_system_directory", return_value=system, create=True), \
                    patch.object(desktop, "_core_window_handles", return_value=children, create=True), \
                    patch.object(desktop, "_foreground_handle", side_effect=focus), \
                    patch.object(desktop, "_inspect_window", side_effect=inspect):
                if accepted:
                    self.assertTrue(desktop.WindowsDevice().verify_packaged_foreground("calculator"))
                else:
                    with self.assertRaises(OSError):
                        desktop.WindowsDevice().verify_packaged_foreground("calculator")

        with patch.object(desktop, "_foreground_handle", return_value=101), \
                patch.object(desktop, "_inspect_window", return_value=frame):
            with self.assertRaises(OSError):
                desktop.WindowsDevice().packaged_window_token("calculator")

    def test_calculator_display_proof_rejects_changed_binding_or_value(self):
        from dataclasses import replace
        device = desktop.WindowsDevice()
        window = observation()
        child = observation(handle=202, pid=84).identity
        bound = (window, child)
        changed = (window, replace(child, process_started=555))
        good = {"complete": True, "matches": 1, "matched": True, "root_id": [1, 2], "runtime_id": [1, 3]}
        variants = (
            (good, good, bound, True),
            (good, dict(good, matches=2), bound, False),
            (good, dict(good, complete=False), bound, False),
            (good, dict(good, matched=False), bound, False),
            (good, dict(good, root_id=[1, 5]), bound, False),
            (good, dict(good, runtime_id=[1, 5]), bound, False),
            (good, good, changed, False),
        )
        for i, (first, second, latest, expected) in enumerate(variants):
            with self.subTest(case=i), \
                    patch.object(device, "_packaged_foreground", side_effect=(bound, bound, latest)) as verify, \
                    patch.object(desktop, "_uia_read", side_effect=(first, second)) as read:
                if expected:
                    self.assertTrue(device.verify_calculator_display("Synthetic display: 42"))
                    self.assertEqual(verify.call_count, 3)
                    self.assertTrue(all(call.args == ("calculator",) for call in verify.call_args_list))
                    self.assertTrue(all(call.args == (child,) for call in read.call_args_list))
                else:
                    with self.assertRaises(OSError):
                        device.verify_calculator_display("Synthetic display: 42")

    def test_packaged_window_can_minimize_then_restore_only_same_observed_window(self):
        from dataclasses import replace
        from unittest.mock import Mock

        device = desktop.WindowsDevice()
        shown = replace(observation(), application_model_id=desktop.PACKAGED_APPLICATIONS["notepad"])
        minimized = replace(shown, minimized=True)
        stale = replace(shown, identity=observation(started=9999).identity)
        admit = Mock(return_value=True)
        with patch.object(desktop, "time", return_value=1000), \
                patch.object(desktop, "_foreground_handle", return_value=101), \
                patch.object(desktop, "_inspect_window", return_value=shown):
            token = device.packaged_window_token("notepad")
        for desired, before, after in ((True, shown, minimized), (False, minimized, shown)):
            with self.subTest(desired=desired), patch.object(desktop, "time", return_value=1001), \
                    patch.object(desktop, "_inspect_window", side_effect=(before, before, after)), \
                    patch.object(desktop, "_show_window_state") as show:
                self.assertTrue(device.set_packaged_window_state("notepad|" + token, desired, admit=admit))
                show.assert_called_once_with(101, desired)
        with patch.object(desktop, "time", return_value=1001), \
                patch.object(desktop, "_inspect_window", side_effect=(shown, stale)), \
                patch.object(desktop, "_show_window_state") as show:
            with self.assertRaises(OSError):
                device.set_packaged_window_state("notepad|" + token, True, admit=admit)
            show.assert_not_called()
        with patch.object(desktop, "time", return_value=1040), \
                patch.object(desktop, "_inspect_window") as inspect, \
                patch.object(desktop, "_show_window_state") as show:
            with self.assertRaises(OSError):
                device.set_packaged_window_state("notepad|" + token, True, admit=admit)
            inspect.assert_not_called()
            show.assert_not_called()

    def test_calculator_digit_binds_host_button_and_read_only_result_before_admission(self):
        from dataclasses import replace

        device = desktop.WindowsDevice()
        frame = observation()
        child = observation(handle=202, pid=84).identity
        proof = {"complete": True, "matches": 1, "matched": False, "root_id": [1],
                 "runtime_id": [2], "button_matches": 1, "button_id": [3]}
        with patch.object(device, "_packaged_foreground", return_value=(frame, child)), \
                patch.object(desktop, "time", return_value=1000):
            token = device.packaged_switch_token("calculator")
            for invalid in ({"matched": True}, {"button_matches": 2}, {"runtime_id": [3]},
                            {"complete": False}):
                with self.subTest(invalid=invalid), \
                        patch.object(desktop, "_uia_read", return_value=proof | invalid), \
                        patch.object(desktop, "_uia_apply") as native:
                    with self.assertRaises(OSError):
                        device.invoke_calculator_digit("1|" + token, "Result 1", admit=lambda _: True)
                    native.assert_not_called()
            with patch.object(desktop, "_uia_read", return_value=proof) as observe, \
                    patch.object(desktop, "_uia_apply", return_value="proof") as native:
                self.assertEqual(device.invoke_calculator_digit("1|" + token, "Result 1",
                                                                 admit=lambda _: True), "proof")
                observe.assert_called_once_with(child, calculator_label="Result 1", calculator_digit="1")
                button, = native.call_args.args[:1]
                self.assertEqual((button.window, button.control.automation_id), (child, "num1Button"))
                self.assertEqual(native.call_args.kwargs["foreground"], frame.identity)
                self.assertEqual(native.call_args.kwargs["peer"].control.automation_id, "CalculatorResults")
                guard = native.call_args.args[1]
                self.assertTrue(guard("proof"))
                changed = replace(child, process_started=9999)
                with patch.object(device, "_packaged_foreground", return_value=(frame, changed)):
                    self.assertFalse(guard("proof"))


    def test_calculator_result_requires_same_window_control_and_value(self):
        from dataclasses import replace
        frame = replace(observation(), application_model_id=desktop.PACKAGED_APPLICATIONS["calculator"])
        device = desktop.WindowsDevice()
        proof = dict(complete=True, matches=1, root_id=[1, 4], runtime_id=[1, 9],
                     display="Display is 12")
        with (patch.object(desktop, "_enumerate_handles", return_value=(101,)),
              patch.object(desktop, "_inspect_window", return_value=frame),
              patch.object(desktop, "_uia_read", side_effect=(proof, proof))):
            self.assertEqual(device.read_calculator_result(), "Display is 12")
        for different in (dict(proof, display="Display is 13"),
                          dict(proof, runtime_id=[1, 8]), dict(proof, matches=2),
                          dict(proof, display="Cannot divide by zero")):
            with (patch.object(desktop, "_enumerate_handles", return_value=(101,)),
                  patch.object(desktop, "_inspect_window", return_value=frame),
                  patch.object(desktop, "_uia_read", side_effect=(proof, different)),
                  self.assertRaises(OSError)):
                device.read_calculator_result()

    def test_native_field_writer_preserves_intervening_edit_on_the_same_control(self):
        import subprocess

        # Execute the actual native guard in isolation: same control, inert
        # fixture state, no physical input, no effect on any desktop window.
        program = r"""
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.Encoding]::UTF8
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseInput(
    [Console]::In.ReadToEnd(),[ref]$tokens,[ref]$errors)
if ($errors.Count -ne 0) { exit 4 }
$writer = $ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
    $n.Name -ceq 'WriteField'}, $true)
if ($null -eq $writer) { exit 4 }
. ([scriptblock]::Create($writer.Extent.Text))
function SelectionCanApply { return $true }
function SelectionIsCurrent { return $true }
$field = [pscustomobject]@{Current=[pscustomobject]@{IsReadOnly=$false; Value='user revision'}}
$field | Add-Member -MemberType ScriptMethod -Name SetValue -Value {param($v) $this.Current.Value=$v}
$rejected=$false
try { WriteField $field 'jarvis text' 'old value' } catch { $rejected=$true }
if (-not $rejected -or $field.Current.Value -cne 'user revision') { exit 1 }
WriteField $field 'jarvis text' 'user revision'
if ($field.Current.Value -cne 'jarvis text') { exit 2 }
exit 0
"""
        checked = subprocess.run(
            [str(desktop._system_powershell()), "-NoProfile", "-NonInteractive", "-Command", program],
            input=desktop._UIA_READ, encoding="utf-8", capture_output=True, timeout=20)
        self.assertEqual(checked.returncode, 0, "native write must reject changed values before mutation")

    def test_notepad_tooltip_needs_exact_path_and_current_tab_identity(self):
        from contextlib import nullcontext
        from unittest.mock import Mock

        target = Mock()
        target.__str__ = lambda _: "C:/test/a/same.txt"
        target.lstat.return_value = Mock(st_mode=0o100600, st_file_attributes=0, st_ino=1, st_dev=1)
        frame = observation()
        proof = dict(matched=True, root_id=[1, 2], tab_id=[1, 4], tooltip_id=[1, 5])
        device = desktop.WindowsDevice()
        for pair, expected in (
                ((proof, proof), True),
                ((proof, dict(proof, matched=False)), False),
                ((proof, dict(proof, tab_id=[1, 8])), False),
                ((proof, dict(proof, tooltip_id=[1, 6])), False)):
            with (patch.object(device, "_pinned_text_path", return_value=nullcontext(target)),
                  patch.object(device, "_packaged_foreground", return_value=(frame, frame.identity)),
                  patch.object(desktop, "_uia_read", side_effect=pair) as read):
                if expected:
                    self.assertTrue(device.verify_notepad_tab_path(str(target)))
                else:
                    with self.assertRaises(OSError):
                        device.verify_notepad_tab_path(str(target))
                self.assertEqual(read.call_args_list[0].kwargs, {"notepad_path": str(target)})

    def test_saved_notepad_needs_admission_and_exact_proof_without_relaunch(self):
        from contextlib import nullcontext
        from pathlib import Path
        from threading import Event
        from unittest.mock import Mock

        device = desktop.WindowsDevice()
        path, identity = Path("C:/fixture/a/same.txt"), object()
        for admit_result, complete in ((False, False), (True, False), (True, True)):
            with self.subTest(admitted=admit_result, exact=complete):
                cancelled = Event()
                admit = Mock(return_value=admit_result)

                def prove(*args):
                    if not complete:
                        cancelled.set()
                        raise OSError("wrong path")
                    return True

                with (patch.object(device, "_checked_text_file", return_value=nullcontext((path, identity))),
                      patch.object(desktop, "_handoff_notepad", return_value=True) as handoff,
                      patch.object(device, "_verify_notepad_path", side_effect=prove) as proof):
                    if complete:
                        self.assertEqual(device.open_saved_notepad(str(path), "sample", admit=admit,
                                                                  cancelled=cancelled), str(path))
                    else:
                        with self.assertRaises(OSError):
                            device.open_saved_notepad(str(path), "sample", admit=admit, cancelled=cancelled)
                    admit.assert_called_once_with(str(path))
                    if admit_result:
                        handoff.assert_called_once_with(path)
                        proof.assert_called_once_with(path, identity)
                    else:
                        handoff.assert_not_called()
                        proof.assert_not_called()

    def test_activate_window_needs_stable_source_and_observed_foreground_result(self):
        from dataclasses import replace
        target = replace(observation(), application_model_id=desktop.PACKAGED_APPLICATIONS["notepad"])
        device = desktop.WindowsDevice()
        with patch.object(desktop, "_foreground_handle", return_value=101), \
                patch.object(desktop, "_inspect_window", return_value=target), \
                patch.object(desktop, "time", return_value=1000):
            binding = "notepad|" + device.packaged_switch_token("notepad")
            placement = "notepad|" + device.packaged_window_token("notepad")

        for focus, switched, expected, native_calls in (
                ((202, 202, 202, 101, 101), True, True, 1),
                ((202, 202, 202, None, 101, 101), True, True, 1),
                ((202, 202, 202, None, 203), True, False, 1),
                ((202, 202, 202) + (None,) * 12, True, False, 1),
                ((202, 203), True, False, 0),
                ((202, 202, 202, 202, 202), False, False, 1),
                ((202, 202, 202, 203), True, False, 1)):
            with self.subTest(focus=focus), \
                    patch.object(desktop, "_foreground_handle", side_effect=focus), \
                    patch.object(desktop, "_inspect_window", return_value=target), \
                    patch.object(desktop, "_activate_window_once", return_value=switched, create=True) as native, \
                    patch.object(desktop, "time", return_value=1001):
                if expected:
                    self.assertTrue(device.activate_packaged_window(binding, admit=lambda _: True))
                else:
                    with self.assertRaises(OSError):
                        device.activate_packaged_window(binding, admit=lambda _: True)
                self.assertEqual(native.call_count, native_calls)

        with patch.object(desktop, "_foreground_handle", return_value=202), \
                patch.object(desktop, "_inspect_window", return_value=target), \
                patch.object(desktop, "_activate_window_once", create=True) as native, \
                patch.object(desktop, "time", return_value=1001):
            with self.assertRaises(OSError):
                device.activate_packaged_window(placement, admit=lambda _: True)
            with self.assertRaises(OSError):
                device.activate_packaged_window(binding, admit=lambda _: False)
            native.assert_not_called()

    def test_notepad_return_rejects_ambiguity_and_lost_gui_foreground(self):
        from dataclasses import replace
        app = desktop.PACKAGED_APPLICATIONS["notepad"]
        first = replace(observation(handle=101), application_model_id=app)
        second = replace(observation(handle=102), application_model_id=app)
        source = observation(handle=202, pid=desktop.os.getpid())
        windows = {101: first, 102: second, 202: source}
        focus = 202
        device = desktop.WindowsDevice()
        with (patch.object(desktop, "_inspect_window", side_effect=lambda h, **_: windows.get(h)),
              patch.object(desktop, "_foreground_handle", side_effect=lambda: focus),
              patch.object(desktop, "_enumerate_handles", return_value=(101, 102, 202)) as handles,
              patch.object(desktop, "_activate_window_once") as native):
            with self.assertRaisesRegex(OSError, "ambiguous"):
                device.notepad_return_binding(202)
            handles.return_value = (101, 202)
            binding = device.notepad_return_binding(202)

            def lose_focus(_):
                nonlocal focus
                focus = 303
                return True

            with self.assertRaisesRegex(OSError, "changed during admission"):
                device.activate_packaged_window(binding, admit=lose_focus)
            native.assert_not_called()

            focus = 202

            def switch(handle):
                nonlocal focus
                focus = handle
                return True

            native.side_effect = switch
            self.assertTrue(device.activate_packaged_window(binding, admit=lambda _: True))
            native.assert_called_once_with(101)

    def test_activate_hosted_calculator_never_accepts_a_replaced_or_ambiguous_child(self):
        from dataclasses import replace
        from unittest.mock import Mock

        system = Path("C:/Windows/System32")
        original = observation()
        frame = replace(original, class_name="ApplicationFrameWindow", identity=replace(
            original.identity, path=system / "ApplicationFrameHost.exe"))
        child = replace(observation(handle=202, pid=84), class_name="Windows.UI.Core.CoreWindow",
                        application_model_id=desktop.PACKAGED_APPLICATIONS["calculator"])
        reused = replace(child, identity=replace(child.identity, process_started=555))
        device = desktop.WindowsDevice()

        for phase, fault, calls in (
                ("before admission", "reused", 0),
                ("during admission", "ambiguous", 0),
                ("during admission", "reused", 0),
                ("after activation", "reused", 1),
                ("after activation", "ambiguous", 1),
                (None, None, 1)):
            with self.subTest(phase=phase, fault=fault):
                state = {"foreground": 101, "child": child, "handles": (202,)}

                def inspect(handle, **kwargs):
                    return frame if handle == 101 else state["child"]

                def alter():
                    if fault == "reused":
                        state["child"] = reused
                    else:
                        state["handles"] = (202, 204)

                def authorize(_):
                    if phase == "during admission":
                        alter()
                    return True

                def activate(handle):
                    state["foreground"] = handle
                    if phase == "after activation":
                        alter()
                    return True

                admit = Mock(side_effect=authorize)
                with patch.object(desktop, "_system_directory", return_value=system, create=True), \
                        patch.object(desktop, "_core_window_handles", side_effect=lambda _: state["handles"],
                                     create=True), \
                        patch.object(desktop, "_foreground_handle", side_effect=lambda: state["foreground"]), \
                        patch.object(desktop, "_inspect_window", side_effect=inspect), \
                        patch.object(desktop, "_activate_window_once", side_effect=activate, create=True) as native, \
                        patch.object(desktop, "time", return_value=1000):
                    binding = "calculator|" + device.packaged_switch_token("calculator")
                    state["foreground"] = 303
                    if phase == "before admission":
                        alter()
                    if phase is None:
                        self.assertTrue(device.activate_packaged_window(binding, admit=admit))
                    else:
                        with self.assertRaises(OSError):
                            device.activate_packaged_window(binding, admit=admit)
                    self.assertEqual(native.call_count, calls)
                    self.assertEqual(admit.call_count, int(phase != "before admission"))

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
        with patch.object(desktop, "_inspect_window", return_value=self.item) as inspect, \
                patch.object(desktop, "_uia_read", return_value=payload) as read:
            result = desktop.WindowsDevice().observe_controls(self.window)
        self.assertTrue(result.complete)
        self.assertEqual(result.controls[0].runtime_id, (42, 101))
        self.assertNotIn("private name", repr(result))
        read.assert_called_once_with(self.window)
        self.assertEqual([call.kwargs for call in inspect.call_args_list],
                         [{"details": False}, {"details": False}])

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

    def test_unknown_control_name_cannot_reveal_text_or_act_as_a_target(self):
        pane = {**self.row, "control_type": "ControlType.Pane", "name": "synthetic text",
                "patterns": []}
        tree = desktop._parse_controls(self.window, {"complete": True, "controls": [pane]})
        self.assertEqual(tree.controls[0].name, "")
        with self.assertRaises(OSError):
            desktop.select_control(tree, (42, 101), pattern="value")

    def test_edit_name_is_not_a_discovered_value(self):
        tree = desktop._parse_controls(self.window, {"complete": True, "controls": [self.row]})
        self.assertEqual(tree.controls[0].name, "")
        self.assertEqual(tree.controls[0].automation_id, "entry")

    def test_partial_control_tree_is_explicit(self):
        result = desktop._parse_controls(self.window, {
            "complete": False, "controls": [self.row]})
        self.assertFalse(result.complete)

    def test_untyped_explorer_proxy_is_inert_but_keeps_duplicate_identity_visible(self):
        root = {**self.row, "runtime_id": [42, 100], "control_type": "ControlType.Window"}
        proxy = {**self.row, "runtime_id": [42, 101], "control_type": "", "patterns": ["expand", "toggle"],
                 "name": "private", "automation_id": "result"}
        row = {**self.row, "runtime_id": [42, 102], "control_type": "ControlType.ListItem",
               "patterns": ["select"], "automation_id": "result"}
        payload = {"complete": True, "controls": [root, proxy, row]}
        tree = desktop._parse_controls(self.window, payload)
        self.assertTrue(tree.complete)
        self.assertEqual((tree.controls[1].name, tree.controls[1].patterns), ("", ()))
        self.assertEqual(tree.controls[1].automation_id, "result")
        with self.assertRaises(OSError):
            desktop.select_control(tree, (42, 101), pattern="expand")
        device = desktop.WindowsDevice()
        with patch.object(device, "observe_foreground_controls", return_value=tree):
            with self.assertRaises(OSError):
                device.foreground_item_token("result")

    def test_private_search_label_change_invalidates_same_list_row_binding(self):
        root = {**self.row, "runtime_id": [42, 100], "control_type": "ControlType.Window"}
        row = {**self.row, "runtime_id": [42, 101], "control_type": "ControlType.ListItem",
               "automation_id": "0", "name": "", "patterns": ["select", "value"],
               "selection_label_digest": "a" * 64}

        def tree(item):
            return desktop._parse_controls(self.window, {"complete": True, "controls": [root, item]})

        original = tree(row)
        current = tree({**row, "selection_label_digest": "b" * 64})
        target = desktop.select_control(original, (42, 101), pattern="select")
        token = desktop._selection_token(target, 1000) + ":0"
        self.assertEqual(original.controls[1].name, "")
        self.assertNotIn("a" * 64, repr(original.controls[1]))
        device = desktop.WindowsDevice()
        with (patch.object(desktop, "time", return_value=1001),
              patch.object(device, "observe_foreground_controls", return_value=current),
              patch.object(desktop, "_uia_apply") as effect):
            with self.assertRaises(OSError):
                device.select_foreground_item(token, admit=lambda _: True)
            effect.assert_not_called()

    def test_selection_binding_expires_before_native_dispatch(self):
        device = desktop.WindowsDevice()
        row = {**self.row, "control_type": "ControlType.ListItem", "patterns": ["select"]}
        root = {**row, "runtime_id": [42, 100], "control_type": "ControlType.Window"}
        observed = desktop._parse_controls(self.window, {"complete": True, "controls": [root, row]})
        target = desktop.select_control(observed, (42, 101), pattern="select")
        with patch.object(device, "_foreground_item", return_value=target) as observe, \
                patch.object(desktop, "time", return_value=1000):
            token = device.foreground_item_token("entry")
        with patch.object(device, "_foreground_item", return_value=target) as observe, \
                patch.object(desktop, "time", return_value=1031), \
                patch.object(desktop, "_uia_apply") as native:
            with self.assertRaises(OSError):
                device.select_foreground_item(token + ":entry", admit=lambda _: True)
            observe.assert_not_called()
            native.assert_not_called()


    @unittest.skipUnless(sys.platform == "win32", "Windows PowerShell UI Automation guard")
    def test_native_last_guard_rechecks_root_and_focus_before_effect(self):
        import json
        import subprocess
        from textwrap import dedent

        guard = desktop._UIA_READ.split("function SelectionIsCurrent {", 1)[1].split(
            "function SelectionCanApply {", 1)[0]
        harness = dedent("""
            $ErrorActionPreference='Stop'
            Add-Type -Name Foreground -Namespace JarvisInterop -MemberDefinition @"
            public static long Active = 101;
            public static System.IntPtr GetForegroundWindow() { return new System.IntPtr(Active); }
            "@
        """) + _native_foreground_guard() + "function SelectionIsCurrent {" + guard + dedent("""
            function TestRoot($id) {
                $candidate=[pscustomobject]@{ Current=[pscustomobject]@{ ProcessId=42 }; Runtime=$id }
                $candidate | Add-Member -MemberType ScriptMethod -Name GetRuntimeId -Value { return $this.Runtime }
                return $candidate
            }
            function ReadWindowRoot { return $script:freshRoot }
            function ControlIsCurrent($control,$binding) {
                if($script:shiftDuringLeafCheck){[JarvisInterop.Foreground]::Active=102}
                return $true
            }
            $request=[pscustomobject]@{handle=101;pid=42;selection=[pscustomobject]@{root_id=@(42,1)};peer=$null}
            $root=TestRoot @(42,1)
            $process=[pscustomobject]@{HasExited=$false}
            $chosen=[pscustomobject]@{}
            $script:shiftDuringLeafCheck=$false
            $script:freshRoot=$root
            $ok=SelectionIsCurrent
            [JarvisInterop.Foreground]::Active=102
            $wrongFocus=SelectionIsCurrent
            [JarvisInterop.Foreground]::Active=101
            $script:freshRoot=TestRoot @(42,3)
            $differentRoot=SelectionIsCurrent
            $script:freshRoot=$root
            $script:shiftDuringLeafCheck=$true
            $movedFocus=SelectionIsCurrent
            [Console]::WriteLine((@($ok,$wrongFocus,$differentRoot,$movedFocus)|ConvertTo-Json -Compress))
        """)
        child = subprocess.run([str(desktop._system_powershell()), "-NonInteractive", "-NoProfile",
                                "-Command", harness], capture_output=True, text=True, timeout=12,
                               creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertEqual(json.loads(child.stdout), [True, False, False, False])

    @unittest.skipUnless(sys.platform == "win32", "Windows PowerShell UI Automation write guard")
    def test_native_write_guard_rejects_late_focus_root_and_expiry(self):
        import json
        import subprocess
        from textwrap import dedent

        source = desktop._UIA_READ
        guard = "function SelectionIsCurrent {" + source.split("function SelectionIsCurrent {", 1)[1].split(
            "        if (-not (SelectionCanApply))", 1)[0]
        write = source.split("        [Console]::Out.Flush()\n", 1)[1].split(
            "            if ($null -ne $peerPattern) {", 1)[0]
        self.assertIn("$fieldPattern.SetValue", write)
        prefix = dedent("""
            $ErrorActionPreference='Stop'
            Add-Type -Name Foreground -Namespace JarvisInterop -MemberDefinition @"
            public static long Active = 101;
            public static System.IntPtr GetForegroundWindow() { return new System.IntPtr(Active); }
            "@
            function FakeRoot($runtime) {
                $o=[pscustomobject]@{Current=[pscustomobject]@{ProcessId=42}; Runtime=$runtime}
                $o|Add-Member ScriptMethod GetRuntimeId { $this.Runtime }
                return $o
            }
            function ReadWindowRoot { return $script:fakeRoot }
            function ControlIsCurrent($control,$binding) { return $true }
        """)
        body = dedent("""
            $records=@()
            foreach($scenario in @('positive','after_ready','during_value','root_during_value','expiry_during_value','wrong_reply')) {
                $script:fakeRoot=FakeRoot @(42,1)
                [JarvisInterop.Foreground]::Active=101
                $process=[pscustomobject]@{HasExited=$false}
                $request=[pscustomobject]@{handle=101;pid=42;peer=$null;
                    selection=[pscustomobject]@{root_id=@(42,1); expires_at=[DateTimeOffset]::UtcNow.ToUnixTimeSeconds()+60;pattern='value';text='synthetic new'}}
                $chosen=[pscustomobject]@{}
                $script:writes=0
                $script:stored='synthetic original'
                $script:scenario=$scenario
                $peerPattern=$null
                $pattern=[pscustomobject]@{}
                $pattern|Add-Member ScriptProperty Current {
                    if($script:scenario -ceq 'during_value'){[JarvisInterop.Foreground]::Active=102}
                    if($script:scenario -ceq 'root_during_value'){$script:fakeRoot=FakeRoot @(42,9)}
                    if($script:scenario -ceq 'expiry_during_value'){$request.selection.expires_at=0}
                    [pscustomobject]@{Value=$script:stored;IsReadOnly=$false}
                }
                $pattern|Add-Member ScriptMethod SetValue {
                    param($value); $script:writes++; $script:stored=$value
                }
                if(-not (SelectionCanApply)){throw 'fixture not ready'}
                if($scenario -ceq 'after_ready'){[JarvisInterop.Foreground]::Active=102}
                $reply=if($scenario -ceq 'wrong_reply'){'DENY'}else{'APPLY'}
                [Console]::SetIn([IO.StringReader]::new($reply))
                $failure=''
                try {
        """)
        suffix = dedent("""
                        WriteField $pattern $request.selection.text 'synthetic original'
                    }
                } catch { $failure=$_.Exception.Message }
                $records += [pscustomobject]@{scenario=$scenario;writes=$script:writes;unchanged=$script:stored -ceq 'synthetic original';why=$failure}
            }
            $records | ConvertTo-Json -Compress
        """)
        child = subprocess.run([str(desktop._system_powershell()), "-NonInteractive", "-NoProfile",
                                "-Command", prefix + _native_foreground_guard() + guard + body + write + suffix],
                               capture_output=True, text=True, timeout=15,
                               creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(child.returncode, 0, child.stderr)
        cases = json.loads(child.stdout)
        self.assertEqual([case["writes"] for case in cases], [1, 0, 0, 0, 0, 0])
        self.assertEqual([case["unchanged"] for case in cases], [False, True, True, True, True, True])
        not_admitted = "selection not admitted or target changed"
        changed = "target changed or expired before write"
        self.assertEqual([case["why"] for case in cases],
                         ["", not_admitted, changed, changed, changed, not_admitted])

    def test_expired_observation_cannot_reach_apply(self):
        import io
        import json
        from unittest.mock import Mock

        row = {**self.row, "control_type": "ControlType.ListItem", "patterns": ["select"]}
        root = {**row, "runtime_id": [42, 100], "control_type": "ControlType.Window"}
        observed = desktop._parse_controls(self.window, {"complete": True, "controls": [root, row]})
        target = desktop.select_control(observed, (42, 101), pattern="select")
        binding = desktop._selection_token(target, 1000) + ":entry"
        device = desktop.WindowsDevice()

        for expiry in ("ready", "admitted", None):
            with self.subTest(expiry=expiry):
                now = [1030]
                stdin = Mock(spec=io.StringIO)

                def receive():
                    if expiry == "ready":
                        now[0] = 1031
                    return "READY\n"

                def authorize(_):
                    if expiry == "admitted":
                        now[0] = 1031
                    return True

                stdout = io.StringIO("VERIFIED\n")
                child = Mock(stdin=stdin, stdout=Mock(wraps=stdout), wait=Mock(return_value=0))
                child.stdout.readline = Mock(side_effect=lambda: receive() if child.stdout.readline.call_count == 1 else stdout.readline())
                admit = Mock(side_effect=authorize)
                with patch.object(device, "_foreground_item", return_value=target), \
                        patch.object(desktop, "time", side_effect=lambda: now[0]), \
                        patch.object(desktop, "_system_powershell", return_value=Path("powershell.exe")), \
                        patch.object(desktop, "_require_window_identity"), \
                        patch.object(desktop.subprocess, "Popen", return_value=child):
                    if expiry is None:
                        device.select_foreground_item(binding, admit=admit)
                    else:
                        with self.assertRaises(OSError):
                            device.select_foreground_item(binding, admit=admit)
                request = json.loads(stdin.write.call_args_list[0].args[0])
                if expiry is None:
                    self.assertEqual(request["selection"]["expires_at"], 1031)
                    self.assertEqual(stdin.write.call_args_list[1].args, ("APPLY\n",))
                else:
                    self.assertEqual(stdin.write.call_count, 1)
                self.assertEqual(admit.call_count, 0 if expiry == "ready" else 1)

    def test_selection_binding_rejects_same_control_id_in_a_different_window(self):
        source = self.window
        other = observation(handle=source.handle + 1).identity
        row = {**self.row, "control_type": "ControlType.ListItem", "patterns": ["select"]}
        root = {**row, "runtime_id": [42, 100], "control_type": "ControlType.Window"}

        def target(window):
            tree = desktop._parse_controls(window, {"complete": True, "controls": [root, row]})
            return desktop.select_control(tree, (42, 101), pattern="select")

        device = desktop.WindowsDevice()
        old = target(source)
        with patch.object(device, "_foreground_item", return_value=old):
            token = device.foreground_item_token("entry")
        with patch.object(device, "_foreground_item", return_value=target(other)), \
                patch.object(desktop, "_uia_apply") as native:
            with self.assertRaises(OSError):
                device.select_foreground_item(token + ":entry", admit=lambda _: True)
            native.assert_not_called()


    def test_menu_binding_is_limited_to_menu_item_and_expand_operation(self):
        node = {**self.row, "control_type": "ControlType.MenuItem", "patterns": ["expand"]}
        root = {**self.row, "runtime_id": [42, 100], "control_type": "ControlType.Window"}
        device = desktop.WindowsDevice()

        def tree(row):
            return desktop._parse_controls(self.window, {"complete": True, "controls": [root, row]})

        with patch.object(desktop, "_inspect_window", return_value=self.item), \
                patch.object(desktop, "_foreground_handle", return_value=self.window.handle), \
                patch.object(device, "observe_controls", return_value=tree(node)):
            binding = device.foreground_menu_token("entry") + ":entry"
            with patch.object(desktop, "_uia_apply", return_value="menu") as native:
                self.assertEqual(device.expand_foreground_menu(binding, admit=lambda _: True), "menu")
                self.assertEqual(native.call_args.args[0].pattern, "expand")
                with self.assertRaises(OSError):
                    device.select_foreground_item(binding, admit=lambda _: True)
                native.assert_called_once()
        with patch.object(desktop, "_inspect_window", return_value=self.item), \
                patch.object(desktop, "_foreground_handle", return_value=self.window.handle), \
                patch.object(device, "observe_controls",
                             return_value=tree({**node, "control_type": "ControlType.ComboBox"})):
            with self.assertRaises(OSError):
                device.foreground_menu_token("entry")

    def test_two_field_bindings_share_one_observation_and_reject_stale_peer(self):
        device = desktop.WindowsDevice()
        first = {**self.row, "automation_id": "first"}
        second = {**self.row, "automation_id": "second", "runtime_id": [42, 102]}
        root = {**self.row, "automation_id": "root", "runtime_id": [42, 100],
                "control_type": "ControlType.Window"}
        tree = desktop._parse_controls(self.window, {"complete": True, "controls": [root, first, second]})
        targets = tuple(desktop.select_control(tree, (42, i), pattern="value") for i in (101, 102))
        pair = tuple(desktop._selection_token(target, stamp) + ":" + target.control.automation_id
                     for target, stamp in zip(targets, (1000, 999), strict=True))
        with patch.object(device, "observe_foreground_controls", return_value=tree) as observe, \
                patch.object(desktop, "time", return_value=1029), \
                patch.object(desktop, "_uia_apply", return_value="bound") as native:
            self.assertEqual(device.copy_foreground_field(pair, admit=lambda _: True), "bound")
            observe.assert_called_once_with()
            self.assertEqual(native.call_args.kwargs["expires_at"], 1030)
            self.assertEqual(native.call_args.kwargs["peer"], targets[1])
        with patch.object(device, "observe_foreground_controls") as observe, \
                patch.object(desktop, "time", return_value=1030), \
                patch.object(desktop, "_uia_apply") as native:
            with self.assertRaises(OSError):
                device.copy_foreground_field(pair, admit=lambda _: True)
            observe.assert_not_called()
            native.assert_not_called()

    def test_action_target_excludes_root_and_rejects_pattern_or_identity_changes(self):
        root = {**self.row, "runtime_id": [42, 100], "control_type": "ControlType.Window",
                "automation_id": "root"}
        row = self.row

        def tree(*rows):
            return desktop._parse_controls(self.window, {"complete": True, "controls": [root, *rows]})

        original = tree(row)
        with self.assertRaises(OSError):
            desktop.select_control(original, (42, 100), pattern="value")
        with self.assertRaises(OSError):
            desktop.select_control(original, (42, 101), pattern="invoke")
        with self.assertRaises(ValueError):
            desktop.select_control(original, (42, 101), pattern="coordinates")
        target = desktop.select_control(original, (42, 101), pattern="value")
        self.assertEqual(desktop._resolve_control(original, target).runtime_id, (42, 101))
        for changed in ({**row, "patterns": ["invoke"]},
                        {**row, "automation_id": "other-entry"},
                        {**row, "offscreen": True}):
            with self.subTest(changed=changed), self.assertRaises(OSError):
                desktop._resolve_control(tree(changed), target)


    def test_only_an_explicit_available_control_in_a_complete_tree_can_be_selected(self):
        row = self.row
        root = {**row, "runtime_id": [42, 100], "control_type": "ControlType.Window"}
        complete = desktop._parse_controls(self.window, {"complete": True, "controls": [root, row]})
        target = desktop.select_control(complete, (42, 101), pattern="value")
        self.assertEqual(target.window, self.window)
        self.assertEqual(target.control.runtime_id, (42, 101))
        with self.assertRaises(OSError):
            desktop.select_control(complete, (42, 102), pattern="value")
        for partial, candidate in ((True, row), (False, {**row, "enabled": False}),
                                   (False, {**row, "offscreen": True}),
                                   (False, {**row, "password": True, "name": "", "automation_id": ""})):
            with self.subTest(partial=partial, candidate=candidate), self.assertRaises(OSError):
                tree = desktop._parse_controls(self.window, {"complete": not partial, "controls": [root, candidate]})
                desktop.select_control(tree, (42, 101), pattern="value")
