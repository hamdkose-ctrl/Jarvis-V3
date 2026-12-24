"""Run the real panel script with only the Windows display provider replaced."""

import sys
import unittest
from unittest.mock import patch

from jarvis import windows_device


_CIM_FIXTURE = r"""
function Get-CimInstance {
    param($Namespace, $ClassName)
    if ($Namespace -ne 'root/wmi') { throw 'wrong namespace' }
    switch ($ClassName) {
        'WmiMonitorBrightness' {
            [pscustomobject]@{Active=$true; InstanceName='test-panel'; Level=@(99,100); CurrentBrightness=100}
        }
        'WmiMonitorBrightnessMethods' {
            [pscustomobject]@{Active=$true; InstanceName='test-panel'}
        }
        default { throw 'wrong class' }
    }
}
function Invoke-CimMethod {
    param($InputObject, $MethodName, $Arguments)
    if ($MethodName -ne 'WmiSetBrightness' -or $Arguments.Timeout -ne 0) { throw 'wrong invocation' }
    __PROVIDER_RESULT__
}
"""


@unittest.skipUnless(sys.platform == "win32", "Windows PowerShell only")
class PanelAdapterTests(unittest.TestCase):
    def write(self, result, *, target="test-panel", level=99):
        fixture_script = _CIM_FIXTURE.replace("__PROVIDER_RESULT__", result)
        with patch.object(windows_device, "_PANEL", fixture_script + windows_device._PANEL):
            windows_device.WindowsDevice().write_level("pc.set_brightness", target, level)

    def test_numeric_success_and_provider_result_without_numeric_status(self):
        # CIM completing a call is not a receipt. WindowsWorker separately
        # requires the same panel and requested level on the next real read.
        for result in ("[pscustomobject]@{ReturnValue=[uint32]0}",
                       "[pscustomobject]@{ReturnValue=$true}",
                       "[pscustomobject]@{ReturnValue=$false}",
                       "[pscustomobject]@{}"):
            with self.subTest(result=result):
                self.assertIsNone(self.write(result))

    def test_cim_exception_nonzero_status_or_unexpected_type_fails(self):
        for result in ("throw 'provider rejected the write'",
                       "[pscustomobject]@{ReturnValue=[uint32]2}",
                       "[pscustomobject]@{ReturnValue='0'}"):
            with self.subTest(result=result):
                with self.assertRaises(OSError):
                    self.write(result)

    def test_wrong_panel_and_unsupported_level_cannot_write(self):
        for target, level in (("unknown-panel", 99), ("test-panel", 98)):
            with self.subTest(target=target, level=level):
                with self.assertRaises(OSError):
                    self.write("[pscustomobject]@{ReturnValue=[uint32]0}", target=target, level=level)


class SearchResultBindingTests(unittest.TestCase):
    def setUp(self):
        from jarvis.windows_device import ControlObservation, Window
        from pathlib import Path
        self.window = Window(Path("C:/Windows/explorer.exe"), 21, 42, 99, 8)
        self.root = ControlObservation((1,), "", "", "ControlType.Window", True, False, False, ())

    def item(self, number, label, *, masked=False):
        from hashlib import sha256
        from jarvis.windows_device import ControlObservation
        runtime = (2, number)
        digest = sha256(f"42:99:2,{number}:{label}".encode()).hexdigest() if masked else ""
        return ControlObservation(runtime, str(number), "" if masked else label,
                                  "ControlType.ListItem", True, False, False, ("select",), digest)

    def bind(self, label, *items, complete=True):
        from jarvis.windows_device import ControlTree, bind_search_result
        return bind_search_result(ControlTree(self.window, (self.root, *items), complete), label)

    def test_exact_masked_search_result_can_be_bound_without_unmasking(self):
        target = self.bind("Lale 712", self.item(3, "Lale 712", masked=True), self.item(4, "Lale 713"))
        self.assertEqual(target.control.automation_id, "3")
        self.assertEqual(target.control.name, "")

    def test_rejects_ambiguous_partial_and_incomplete_results(self):
        item = self.item(3, "Lale 712")
        for query, items, complete in (
            ("Lale", (item,), True),
            ("Lale 712", (item, self.item(4, "Lale 712", masked=True)), True),
            ("Lale 712", (item,), False),
        ):
            with self.subTest(query=query, complete=complete), self.assertRaises(OSError):
                self.bind(query, *items, complete=complete)


    def test_menu_binds_unique_expandable_item_not_button_even_if_names_match(self):
        from dataclasses import replace
        from jarvis.windows_device import ControlTree, WindowsDevice
        from unittest.mock import patch
        button = replace(self.item(7, "Preview only"), control_type="ControlType.Button", patterns=("invoke",))
        menu = replace(self.item(8, "Preview only"), control_type="ControlType.MenuItem", patterns=("expand",))
        device = WindowsDevice()
        tree = ControlTree(self.window, (self.root, button, menu), True)
        with patch.object(device, "observe_foreground_controls", return_value=tree):
            self.assertTrue(device.observe_named_menu(self.window, "Preview only").endswith(":8"))
            with self.assertRaises(OSError):
                device.observe_named_menu(replace(self.window, handle=44), "Preview only")
            with self.assertRaises(OSError):
                device.observe_named_menu(self.window, "Preview")
        duplicate = replace(menu, runtime_id=(2, 9), automation_id="9")
        tree = replace(tree, controls=tree.controls + (duplicate,))
        with patch.object(device, "observe_foreground_controls", return_value=tree), self.assertRaises(OSError):
            device.observe_named_menu(self.window, "Preview only")


    def test_form_uses_only_distinct_bound_read_only_labels(self):
        from dataclasses import replace
        from hashlib import sha256
        from jarvis.windows_device import ControlTree, WindowsDevice
        from unittest.mock import patch

        def form_field(index, label_index, label):
            data = f"42:99:2,{index}|3,{label_index}:{label}".encode()
            return replace(self.item(index, ""), control_type="ControlType.Edit", patterns=("value",),
                           selection_label_digest=sha256(data).hexdigest(),
                           field_label_runtime_id=(3, label_index))

        left = form_field(3, 4, "Address")
        right = form_field(5, 6, "City")
        unrelated = replace(self.item(8, "City"), control_type="ControlType.Edit", patterns=("value",))
        device = WindowsDevice()
        def observe(*items, labels=("Address", "City")):
            with patch.object(device, "observe_foreground_controls",
                              return_value=ControlTree(self.window, (self.root, *items), True)):
                return device.observe_named_form(self.window, labels)

        self.assertEqual(tuple(item.rsplit(":", 1)[1] for item in observe(left, right, unrelated)), ("3", "5"))
        with self.assertRaises(OSError):
            observe(left, unrelated)
        with self.assertRaises(OSError):
            observe(left, right, form_field(9, 10, "City"))
        with self.assertRaises(OSError):
            observe(left, replace(right, field_label_runtime_id=(3, 40)))
        with self.assertRaises(ValueError):
            observe(left, right, labels=("Address", "Address"))


class VisibleTextTests(unittest.TestCase):
    def test_visible_text_prefers_structured_label_and_limits_fallback(self):
        from jarvis.screen_ocr import _WINDOW_MATCH

        initial = _WINDOW_MATCH.index("$initial = InspectVisibleText")
        engine = _WINDOW_MATCH.index("::TryCreateFromLanguage")
        current = _WINDOW_MATCH.index("$current = InspectVisibleText")
        capture = _WINDOW_MATCH.index("$pixels = [JarvisWindowPixels]::Read")
        self.assertLess(initial, engine)
        self.assertIn("@{method='uia'}", _WINDOW_MATCH[initial:engine])
        self.assertIn("$type -ceq 'ControlType.Text'", _WINDOW_MATCH[:initial])
        self.assertIn("$c.IsPassword", _WINDOW_MATCH[:initial])
        self.assertLess(engine, current)
        self.assertLess(current, capture)
        self.assertIn("[void](InspectVisibleText)", _WINDOW_MATCH[capture:])

    def test_visible_text_cancels_and_reaps_local_helper(self):
        from pathlib import Path
        from threading import Event
        import subprocess
        from unittest.mock import MagicMock
        from jarvis.screen_ocr import find_visible_line
        from jarvis.windows_device import Window

        cancelled = Event()
        child = MagicMock()
        child.__enter__.return_value = child
        child.poll.return_value = None

        def interrupted(*args, **kwargs):
            cancelled.set()
            raise subprocess.TimeoutExpired("local screen helper", 0.05)

        child.communicate.side_effect = interrupted
        window = Window(Path("C:/Windows/notepad.exe"), 21, 42, 99, 8)
        shell = Path("C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
        with patch("jarvis.screen_ocr.subprocess.Popen", return_value=child) as launch:
            with self.assertRaises(OSError):
                find_visible_line(window, "Test metni", cancelled=cancelled, powershell=lambda: shell)
        self.assertEqual(launch.call_args.args[0][0], str(shell))
        child.kill.assert_called_once_with()
        child.wait.assert_called_once_with()

    def test_visible_text_discards_result_after_focus_change_or_cancellation(self):
        from pathlib import Path
        from threading import Event
        from jarvis.windows_device import Window, WindowObservation

        device = windows_device.WindowsDevice()
        window = Window(Path("C:/Windows/notepad.exe"), 21, 42, 99, 8)
        row = WindowObservation(window, "TestWindow", "Synthetic")
        cancelled = Event()
        foreground = 42

        def read(*args, **kwargs):
            nonlocal foreground
            foreground = 56
            return "ocr"

        with (
            patch.object(windows_device, "_inspect_window", return_value=row),
            patch.object(windows_device, "_foreground_handle", side_effect=lambda: foreground),
            patch("jarvis.screen_ocr.find_visible_line", side_effect=read) as ocr,
        ):
            with self.assertRaises(OSError):
                device.find_visible_text(window, "Test metni", cancelled=cancelled)
            cancelled.set()
            foreground = 42
            with self.assertRaises(OSError):
                device.find_visible_text(window, "Test metni", cancelled=cancelled)
            ocr.assert_called_once_with(window, "Test metni", cancelled=cancelled,
                                        powershell=windows_device._system_powershell)
