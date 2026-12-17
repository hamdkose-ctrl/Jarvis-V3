"""Synthetic desktop measurement reports never turn missing evidence into PASS."""
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from jarvis import windows_device as desktop

measure = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "measure_desktop.py"))
ocr = measure["measure_ocr"]
uia = measure["measure_uia"]


class DesktopMeasurementTests(unittest.TestCase):
    def test_exact_turkish_label_scoring_does_not_accept_substrings(self):
        score = measure["_label_score"]
        self.assertEqual(score("İstanbul 42\nBaşvuru 17\n"), 2)
        self.assertEqual(score("Istanbul 42\nBaşvuru 170\n"), 0)
        self.assertEqual(score("İstanbul 42\nİstanbul 42\n"), 1)

    def test_native_powershell_scripts_parse_without_running_actions(self):
        # Real Windows PowerShell parser, not a mock or a real device effect.
        parser = (
            "$ErrorActionPreference='Stop'; "
            "[Console]::InputEncoding=[Text.Encoding]::UTF8; "
            "$tokens=$null; $errors=$null; "
            "[void][System.Management.Automation.Language.Parser]::ParseInput("
            "[Console]::In.ReadToEnd(), [ref]$tokens, [ref]$errors); "
            "if ($errors.Count -ne 0) { exit 1 }; exit 0")
        for source in (desktop._UIA_READ, desktop._NOTEPAD_OPEN, measure["FIXTURE"], measure["_WINDOWS_OCR"]):
            with self.subTest(script="uia" if source == desktop._UIA_READ else "fixture"):
                result = subprocess.run(
                    [str(desktop._system_powershell()), "-NoProfile", "-NonInteractive",
                     "-Command", parser], input=source, encoding="utf-8",
                    capture_output=True, timeout=20)
                self.assertEqual(result.returncode, 0, "PowerShell parser rejected script")

    def test_invalid_repeat_count_never_creates_a_pass(self):
        for repeats in (0, -1, True, 4, 1.0):
            with self.subTest(repeats=repeats):
                with self.assertRaises(ValueError):
                    uia(Mock(), 1, repeats)
                with self.assertRaises(ValueError):
                    ocr(None, Path("fixture.png"), repeats)

    def test_missing_ocr_is_unmeasured_not_success(self):
        self.assertEqual(ocr(None, Path("fixture.png"), 1)["status"], "unmeasured")
        self.assertEqual(ocr(Path("missing.exe"), Path("fixture.png"), 1)["status"],
                         "unmeasured")

    def test_ocr_failed_or_wrong_result_never_reports_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            exe = Path(directory) / "tesseract.exe"
            exe.touch()
            version = subprocess.CompletedProcess([], 0, b"tesseract v5.5.0\n", b"")
            for result, expected in (
                    (subprocess.TimeoutExpired("ocr", 1), "unmeasured"),
                    (subprocess.CompletedProcess([], 0, b"wrong", b""), "fail"),
                    (subprocess.CompletedProcess([], 0, "İstanbul 42\nBaşvuru 17\n".encode(), b""),
                     "pass")):
                with self.subTest(expected=expected):
                    with patch.object(subprocess, "run", side_effect=(version, result)):
                        report = ocr(exe, Path("fixture.png"), 1)
                    self.assertEqual(report["status"], expected)
                    self.assertNotIn("fixture.png", repr(report))
                    self.assertNotIn("İstanbul", repr(report))
                    self.assertEqual(report["scope"], "synthetic_form_render_not_screen_capture")

    def test_windows_ocr_reports_wrong_and_unmeasured_separately(self):
        for response, expected in (
                (subprocess.TimeoutExpired("ocr", 1), "unmeasured"),
                (subprocess.CompletedProcess([], 0, "Başvuru 170", ""), "fail"),
                (subprocess.CompletedProcess([], 0, "İstanbul 42\nBaşvuru 17", ""), "pass")):
            with self.subTest(expected=expected), patch.object(subprocess, "run", side_effect=[response]):
                report = measure["measure_windows_ocr"](Path("fixture.png"), 1)
                self.assertEqual(report["status"], expected)
                self.assertNotIn("fixture.png", repr(report))
                self.assertEqual(report["scope"], "synthetic_form_render_not_screen_capture")

    def test_uia_never_inspects_controls_of_a_foreign_process(self):
        process = Mock(pid=42)
        process.poll.return_value = None
        wrong = desktop.WindowObservation(desktop.Window(Path("C:/test.exe"), 43, 1, 5, 7),
                                          "Test", "private")
        device = Mock()
        with patch.dict(uia.__globals__, {"_inspect_window": Mock(return_value=wrong),
                                          "WindowsDevice": Mock(return_value=device)}):
            report = uia(process, 1, 1)
        device.observe_controls.assert_not_called()
        self.assertEqual(report["status"], "unmeasured")
        self.assertEqual(report["correct"], 0)

    def test_uia_requires_complete_tree_and_keeps_editable_name_masked(self):
        process = Mock(pid=42)
        process.poll.return_value = None
        identity = desktop.Window(Path("C:/test.exe"), 42, 1, 5, 7)
        window = desktop.WindowObservation(identity, "Test", "private")

        def item(key, kind, name, patterns=()):
            return desktop.ControlObservation((42, key), str(key), name, kind,
                                              True, False, False, patterns)

        for complete, label, field_name, expected in (
                (False, "Başvuru 17", "", "unmeasured"),
                (True, "Başvuru 170", "", "fail"),
                (True, "Başvuru 17", "private", "fail"),
                (True, "Başvuru 17", "", "pass")):
            with self.subTest(expected=expected):
                controls = (item(1, "ControlType.Window", ""),
                            item(2, "ControlType.Button", "İstanbul 42", ("invoke",)),
                            item(3, "ControlType.Button", label, ("invoke",)),
                            item(4, "ControlType.Edit", field_name, ("value",)))
                device = Mock()
                device.observe_controls.return_value = desktop.ControlTree(identity, controls, complete)
                with patch.dict(uia.__globals__, {"_inspect_window": Mock(return_value=window),
                                                  "WindowsDevice": Mock(return_value=device)}):
                    report = uia(process, 1, 1)
                self.assertEqual(report["status"], expected)
                self.assertNotIn("private", repr(report))


if __name__ == "__main__":
    unittest.main()
