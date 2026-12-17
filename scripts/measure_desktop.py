r"""Explicit Windows synthetic desktop measurement; not product acceptance.

Run from a clean checkout with the locked environment:
    uv run python scripts/measure_desktop.py --run
Optional: --windows-ocr for installed Turkish Windows OCR; or --tesseract C:\...\tesseract.exe (locally installed tur+eng).
Only a disposable form owned by this measurement is observed/rendered.
"""
import argparse
import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
from time import monotonic, perf_counter, sleep
import unicodedata

from jarvis.windows_device import (
    WindowsDevice, _inspect_window, _system_powershell,
)

LABELS = ("İstanbul 42", "Başvuru 17")
FIXTURE = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase
$dir = $env:JARVIS_DESKTOP_FIXTURE_DIR
$form = [Windows.Window]::new()
$form.Title = 'JARVIS synthetic measurement'
$form.Width = 560
$form.Height = 270
$form.ShowActivated = $false
$form.ShowInTaskbar = $false
$form.WindowStartupLocation = 'CenterScreen'
$panel = [Windows.Controls.StackPanel]::new()
$panel.Background = [Windows.Media.Brushes]::White
$panel.Margin = [Windows.Thickness]::new(20)
foreach ($label in @('İstanbul 42','Başvuru 17')) {
    $button = [Windows.Controls.Button]::new()
    $button.Content = $label
    $button.FontSize = 20
    $button.Height = 43
    $button.Margin = [Windows.Thickness]::new(0,0,0,10)
    [Windows.Automation.AutomationProperties]::SetName($button, $label)
    [void]$panel.Children.Add($button)
}
$entry = [Windows.Controls.TextBox]::new()
$entry.Text = 'Deneme 73'
$entry.FontSize = 20
[Windows.Automation.AutomationProperties]::SetAutomationId($entry, 'fixture_entry')
[Windows.Automation.AutomationProperties]::SetName($entry, 'Synthetic input')
[void]$panel.Children.Add($entry)
$form.Content = $panel
$timer = [Windows.Threading.DispatcherTimer]::new()
$timer.Interval = [TimeSpan]::FromMinutes(3)
$timer.Add_Tick({ $timer.Stop(); $form.Close() })
$form.Add_Closed({ [Windows.Threading.Dispatcher]::CurrentDispatcher.InvokeShutdown() })
$form.Show()
$form.UpdateLayout()
$bitmap = [Windows.Media.Imaging.RenderTargetBitmap]::new(
    [int][Math]::Ceiling($panel.ActualWidth), [int][Math]::Ceiling($panel.ActualHeight),
    96, 96, [Windows.Media.PixelFormats]::Pbgra32)
$bitmap.Render($panel)
$encoder = [Windows.Media.Imaging.PngBitmapEncoder]::new()
$encoder.Frames.Add([Windows.Media.Imaging.BitmapFrame]::Create($bitmap))
$stream = [IO.File]::Create([IO.Path]::Combine($dir, 'fixture.png'))
try { $encoder.Save($stream) } finally { $stream.Dispose() }
$hwnd = [Windows.Interop.WindowInteropHelper]::new($form).Handle.ToInt64()
$metadata = @{pid=$PID;handle=$hwnd} | ConvertTo-Json -Compress
$staging = [IO.Path]::Combine($dir, 'ready.tmp')
[IO.File]::WriteAllText($staging, $metadata)
[IO.File]::Move($staging, [IO.Path]::Combine($dir, 'ready.json'))
$timer.Start()
[Windows.Threading.Dispatcher]::Run()
"""

_WINDOWS_OCR = r"""
$ErrorActionPreference = 'Stop'
[Console]::InputEncoding = [Text.Encoding]::UTF8
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] > $null
[Windows.Storage.Streams.IRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime] > $null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] > $null
[Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime] > $null
[Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime] > $null
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] > $null
[Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime] > $null
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $p = $_.GetParameters()
    $_.Name -ceq 'AsTask' -and $_.IsGenericMethodDefinition -and $p.Length -eq 1 -and
    $p[0].ParameterType.IsGenericType -and $p[0].ParameterType.GetGenericTypeDefinition().Name -ceq 'IAsyncOperation`1'
}
if (@($asTask).Count -ne 1) { throw 'WinRT binding unavailable' }
function Await($op, [Type]$kind) {
    $task = $asTask.MakeGenericMethod($kind).Invoke($null, @($op))
    if (-not $task.Wait(4000)) { throw 'OCR operation timed out' }
    return $task.Result
}
$path = [Console]::ReadLine() | ConvertFrom-Json
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new('tr-TR'))
if ($null -eq $engine) { throw 'Turkish OCR is unavailable' }
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
try {
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    try {
        $observed = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        foreach ($line in $observed.Lines) { [Console]::WriteLine($line.Text) }
    } finally { $bitmap.Dispose() }
} finally { $stream.Dispose() }
"""


def _normalize(text):
    return " ".join(unicodedata.normalize("NFC", text).split())


def _label_score(text):
    # Exact whole lines: no fuzzy matching or model-based guessing.
    lines = {_normalize(line) for line in text.splitlines()}
    return sum(label in lines for label in LABELS)


def _duration(samples):
    if not samples:
        return None
    ordered = sorted(samples)
    return {"samples": len(ordered), "median_ms": round(statistics.median(ordered), 3),
            "max_ms": round(ordered[-1], 3)}


def _sha():
    if subprocess.check_output(["git", "status", "--porcelain"], text=True).strip():
        raise OSError("clean checkout required")
    return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()


@contextmanager
def _fixture():
    with tempfile.TemporaryDirectory(prefix="jarvis-desktop-fixture-") as temp:
        directory = Path(temp)
        env = dict(os.environ, JARVIS_DESKTOP_FIXTURE_DIR=temp)
        # Fixed script; the temporary path is data, not interpolated code.
        process = subprocess.Popen(
            [str(_system_powershell()), "-NoProfile", "-STA", "-NonInteractive",
             "-EncodedCommand", base64.b64encode(FIXTURE.encode("utf-16-le")).decode("ascii")],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            deadline = monotonic() + 30
            ready = directory / "ready.json"
            while not ready.is_file():
                if process.poll() is not None or monotonic() >= deadline:
                    raise OSError("fixture unavailable")
                sleep(0.05)
            record = json.loads(ready.read_text(encoding="utf-8-sig"))
            if (type(record) is not dict or type(record.get("pid")) is not int
                    or record["pid"] != process.pid
                    or type(record.get("handle")) is not int or record["handle"] <= 0
                    or process.poll() is not None):
                raise OSError("fixture identity mismatch")
            image = directory / "fixture.png"
            if not image.is_file() or not 0 < image.stat().st_size <= 8_000_000:
                raise OSError("fixture render unavailable")
            yield process, record["handle"], image
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def _require_repeats(repeats):
    if type(repeats) is not int or not 1 <= repeats <= 3:
        raise ValueError("one to three attempts required")


def measure_uia(process, handle, repeats):
    _require_repeats(repeats)
    device = WindowsDevice()
    timings = []
    correct = 0
    observed = 0
    for _ in range(repeats):
        started = perf_counter()
        try:
            if process.poll() is not None:
                raise OSError("fixture exited")
            window = _inspect_window(handle)
            if window is None or window.identity.pid != process.pid:
                raise OSError("fixture window changed")
            tree = device.observe_controls(window.identity)
            if not tree.complete:
                raise OSError("incomplete tree")
            observed += 1
            names = {item.name for item in tree.controls
                     if item.control_type == "ControlType.Button" and "invoke" in item.patterns
                     and item.enabled and not item.offscreen and not item.password}
            fields = [item for item in tree.controls if item.control_type == "ControlType.Edit"
                      and "value" in item.patterns and item.enabled and not item.password
                      and not item.offscreen]
            # The current product masks editable names. Confirm one masked
            # target structurally, without reading its value or weakening masking.
            if (all(label in names for label in LABELS) and len(fields) == 1 and not fields[0].name
                    and process.poll() is None):
                correct += 1
        except (OSError, ValueError):
            pass
        finally:
            timings.append((perf_counter() - started) * 1000)
    return {"method": "win32_uia", "scope": "actual_synthetic_window_read_only",
            "status": "pass" if correct == repeats else ("fail" if observed else "unmeasured"),
            "attempts": repeats, "complete_trees": observed, "correct": correct,
            "latency": _duration(timings)}


def measure_ocr(executable, image, repeats):
    _require_repeats(repeats)
    scope = "synthetic_form_render_not_screen_capture"
    if executable is None:
        return {"method": "tesseract", "scope": scope, "status": "unmeasured",
                "reason": "not_requested"}
    if not executable.is_absolute() or not executable.is_file():
        return {"method": "tesseract", "scope": scope, "status": "unmeasured",
                "reason": "executable_unavailable"}
    timings = []
    correct = 0
    completed = 0
    try:
        version = subprocess.run([str(executable), "--version"], check=True,
                                 capture_output=True, timeout=10)
        version_line = version.stdout.decode("utf-8", errors="replace").splitlines()[0]
        # Only a bounded version token, not stdout or local paths.
        fields = version_line.split()
        if len(fields) < 2 or fields[0].lower() != "tesseract":
            raise ValueError("invalid version")
        version_token = fields[1]
        if not version_token.isascii() or len(version_token) > 80 or not all(
                char.isalnum() or char in ".-+" for char in version_token):
            raise ValueError("invalid version")
        for _ in range(repeats):
            started = perf_counter()
            try:
                result = subprocess.run(
                    [str(executable), str(image), "stdout", "-l", "tur+eng", "--psm", "6"],
                    check=True, capture_output=True, timeout=25)
                text = result.stdout.decode("utf-8", errors="strict")
                completed += 1
                if _label_score(text) == len(LABELS):
                    correct += 1
            except (OSError, subprocess.SubprocessError, UnicodeError):
                pass
            finally:
                timings.append((perf_counter() - started) * 1000)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return {"method": "tesseract", "scope": scope, "status": "unmeasured",
                "reason": "version_unavailable"}
    return {"method": "tesseract", "scope": scope, "version": version_token,
            "status": "pass" if correct == repeats else ("fail" if completed else "unmeasured"),
            "attempts": repeats, "completed": completed, "correct": correct,
            "latency": _duration(timings)}


def measure_windows_ocr(image, repeats):
    _require_repeats(repeats)
    timings = []
    scored = []
    for _ in range(repeats):
        started = perf_counter()
        try:
            output = subprocess.run(
                [str(_system_powershell()), "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_OCR],
                input=json.dumps(str(image)) + "\n", encoding="utf-8",
                capture_output=True, check=True, timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            scored.append(_label_score(output.stdout.lstrip("\ufeff")))
        except (OSError, subprocess.SubprocessError, UnicodeError):
            pass
        finally:
            timings.append((perf_counter() - started) * 1000)
    correct = scored.count(len(LABELS))
    return {"method": "windows_ocr_tr", "scope": "synthetic_form_render_not_screen_capture",
            "status": "pass" if correct == repeats else ("fail" if scored else "unmeasured"),
            "attempts": repeats, "completed": len(scored), "correct": correct,
            "matched_labels": sum(scored), "latency": _duration(timings)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="Open only the disposable test form.")
    parser.add_argument("--repeats", type=int, choices=range(1, 4), default=1)
    ocr = parser.add_mutually_exclusive_group()
    ocr.add_argument("--tesseract", type=Path, help="Explicit installed local OCR executable.")
    ocr.add_argument("--windows-ocr", action="store_true", help="Use the installed local Turkish Windows OCR.")
    args = parser.parse_args()
    if not args.run:
        parser.error("Explicit --run is required.")
    if sys.platform != "win32":
        parser.error("Windows required.")
    try:
        sha = _sha()
        with _fixture() as (process, handle, image):
            rows = [measure_uia(process, handle, args.repeats),
                    measure_windows_ocr(image, args.repeats) if args.windows_ocr else
                    measure_ocr(args.tesseract, image, args.repeats)]
        if _sha() != sha:
            raise OSError("checkout changed")
        print(json.dumps({"sha": sha, "scope": "synthetic_measurement_not_product_acceptance",
                          "results": rows, "vlm": "unmeasured"}, ensure_ascii=True))
        return 0 if (rows[0]["status"] == "pass"
                     and (not (args.windows_ocr or args.tesseract) or rows[1]["status"] == "pass")) else 1
    except (OSError, ValueError, subprocess.SubprocessError):
        print(json.dumps({"status": "unmeasured", "reason": "fixture_or_setup_unavailable"}))
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
