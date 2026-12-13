"""Explicit Windows synthetic desktop measurement; not product acceptance.

Run from a clean checkout with the locked environment:
    uv run python scripts/measure_desktop.py --run
Optional: --tesseract C:\...\tesseract.exe (locally installed tur+eng).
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
    WindowsDevice, _inspect_window, _system_powershell, select_control, value_verified,
)

LABELS = ("İstanbul 42", "Başvuru 17")
ENTRY_VALUE = "Deneme 73"
FIXTURE = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
[Windows.Forms.Application]::EnableVisualStyles()
$dir = $env:JARVIS_DESKTOP_FIXTURE_DIR
$form = [Windows.Forms.Form]::new()
$form.Text = 'JARVIS synthetic measurement'
$form.ClientSize = [Drawing.Size]::new(560, 260)
$form.StartPosition = 'CenterScreen'
$form.Font = [Drawing.Font]::new('Segoe UI', 16)
$first = [Windows.Forms.Label]::new()
$first.Text = 'İstanbul 42'
$first.Location = [Drawing.Point]::new(25, 25)
$first.AutoSize = $true
$second = [Windows.Forms.Label]::new()
$second.Text = 'Başvuru 17'
$second.Location = [Drawing.Point]::new(25, 80)
$second.AutoSize = $true
$entry = [Windows.Forms.TextBox]::new()
$entry.Name = 'fixture_entry'
$entry.AccessibleName = 'Synthetic input'
$entry.Text = 'Deneme 73'
$entry.Location = [Drawing.Point]::new(25, 135)
$entry.Width = 300
$button = [Windows.Forms.Button]::new()
$button.Text = 'Kontrol'
$button.Location = [Drawing.Point]::new(25, 190)
$button.Size = [Drawing.Size]::new(140, 42)
$form.Controls.AddRange(@($first, $second, $entry, $button))
$timer = [Windows.Forms.Timer]::new()
$timer.Interval = 180000
$timer.Add_Tick({ $form.Close() })
$form.Add_Shown({
    $bitmap = [Drawing.Bitmap]::new($form.Width, $form.Height)
    try {
        $form.DrawToBitmap($bitmap, [Drawing.Rectangle]::new(0, 0, $form.Width, $form.Height))
        $bitmap.Save([IO.Path]::Combine($dir, 'fixture.png'), [Drawing.Imaging.ImageFormat]::Png)
    } finally { $bitmap.Dispose() }
    $metadata = @{pid=$PID; handle=$form.Handle.ToInt64()} | ConvertTo-Json -Compress
    $staging = [IO.Path]::Combine($dir, 'ready.tmp')
    [IO.File]::WriteAllText($staging, $metadata)
    [IO.File]::Move($staging, [IO.Path]::Combine($dir, 'ready.json'))
    $timer.Start()
})
try { [void]$form.ShowDialog() }
finally { $timer.Dispose(); $form.Dispose() }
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
            names = {item.name for item in tree.controls if not item.password}
            candidates = [item for item in tree.controls if item.name == "Synthetic input"
                          and "value" in item.patterns and not item.password]
            if len(candidates) == 1:
                target = select_control(tree, candidates[0].runtime_id)
                state = device.observe_control_state(target, "value")
                if (all(label in names for label in LABELS)
                        and value_verified(target, ENTRY_VALUE, state)
                        and state.read_only is False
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="Open only the disposable test form.")
    parser.add_argument("--repeats", type=int, choices=range(1, 4), default=1)
    parser.add_argument("--tesseract", type=Path, help="Explicit installed local OCR executable.")
    args = parser.parse_args()
    if not args.run:
        parser.error("Explicit --run is required.")
    if sys.platform != "win32":
        parser.error("Windows required.")
    try:
        sha = _sha()
        with _fixture() as (process, handle, image):
            rows = [measure_uia(process, handle, args.repeats),
                    measure_ocr(args.tesseract, image, args.repeats)]
        if _sha() != sha:
            raise OSError("checkout changed")
        print(json.dumps({"sha": sha, "scope": "synthetic_measurement_not_product_acceptance",
                          "results": rows, "vlm": "unmeasured"}, ensure_ascii=True))
        return 0 if (rows[0]["status"] == "pass"
                     and (args.tesseract is None or rows[1]["status"] == "pass")) else 1
    except (OSError, ValueError, subprocess.SubprocessError):
        print(json.dumps({"status": "unmeasured", "reason": "fixture_or_setup_unavailable"}))
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
