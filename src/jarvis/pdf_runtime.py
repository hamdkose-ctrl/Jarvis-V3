"""Local bridge from an authorized held PDF into the verified WebView2 host."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from hashlib import file_digest
import json
import os
from pathlib import Path
from shutil import rmtree
from subprocess import DEVNULL, PIPE, Popen, TimeoutExpired
from tempfile import mkdtemp
from threading import Event
from time import monotonic

from .pdf_input import open_pdf_input
from .pdf_protocol import read_response, write_request


RUNTIME_FILES = frozenset(("PdfWebViewHost.exe", "Microsoft.Web.WebView2.Core.dll",
    "Microsoft.Web.WebView2.WinForms.dll", "WebView2Loader.dll", "index.browser.js", "pdfium.wasm"))
_MIB = 1 << 20
_DRAIN_UNVERIFIED = Event()


class PdfRuntimeUnavailable(OSError):
    pass


@dataclass(frozen=True, slots=True)
class PdfBudget:
    input_bytes: int
    output_bytes: int
    pixels: int
    seconds: int


def budget_for(ram_bytes):
    """Size a pilot request from observed free RAM and measured WebView baseline."""
    # Pilot measured up to ~380 MiB private bytes at 198 pages. Leave half
    # available memory untouched and account for input copies in host and WASM.
    remaining = ram_bytes // 2 - 448 * _MIB if type(ram_bytes) is int else 0
    if remaining < _MIB:
        raise PdfRuntimeUnavailable("PDF worker capacity unavailable")
    return PdfBudget(min(remaining // 8, (1 << 31) - 1),
                     min(remaining // 8, 8 * _MIB), min(remaining // 32, 640 * 880), 40)


def verified_executable(directory):
    """Fail closed if the app-installed runtime bundle fails its integrity check."""
    folder = Path(directory)
    try:
        if not folder.is_absolute() or folder.resolve(strict=True) != folder:
            raise ValueError("not the installed PDF runtime location")
        manifest = folder / "hashes.json"
        if manifest.is_symlink() or manifest.stat().st_size > 4096:
            raise ValueError("invalid PDF runtime manifest")
        hashes = json.loads(manifest.read_text(encoding="utf-8"))
        if type(hashes) is not dict or set(hashes) != RUNTIME_FILES:
            raise ValueError("invalid PDF runtime inventory")
        for name, expected in hashes.items():
            path = folder / name
            if path.is_symlink() or path.resolve(strict=True) != path:
                raise ValueError("unexpected PDF runtime link")
            with path.open("rb") as stream:
                if file_digest(stream, "sha256").hexdigest() != expected:
                    raise ValueError("PDF runtime integrity mismatch")
    except (OSError, ValueError) as error:
        raise PdfRuntimeUnavailable("protected PDF runtime unavailable") from error
    return folder / "PdfWebViewHost.exe"


def _wait(process, stop, until):
    notified = False
    while True:
        try:
            return process.wait(timeout=0.08)
        except TimeoutExpired:
            if not notified and (stop.is_set() or monotonic() >= until):
                # Only this invocation's control pipe is writable. No command
                # is sent; one byte asks the host to dispose and drain.
                with suppress(OSError):
                    process.stdin.write(b"\x01")
                    process.stdin.flush()
                notified = True


def _read_output(pipe, command, budget):
    try:
        result = read_response(pipe, command, max_result_bytes=budget.output_bytes,
                               max_pixels=budget.pixels)
        if pipe.read(1):
            raise ValueError("unexpected second PDF response")
        return result
    except (OSError, ValueError):
        pipe.close()
        return None


def _invoke(executable, profile, source, command, budget, stop):
    # The executable and its DLLs come from the verified app bundle. Ignore
    # environment variables that could redirect WebView2 or add browser flags.
    env = {key: value for key, value in os.environ.items()
           if key.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LOCALAPPDATA", "USERPROFILE",
                              "APPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA"}}
    cmd = [str(executable), str(profile), str(budget.input_bytes), str(budget.output_bytes),
           str(budget.pixels), str(budget.seconds * 1000)]
    with Popen(cmd, stdin=PIPE, stdout=PIPE, stderr=DEVNULL, cwd=executable.parent,
               creationflags=0x08000000, env=env) as process:
        with ThreadPoolExecutor(max_workers=1) as reader:
            reply = reader.submit(_read_output, process.stdout, command, budget)
            try:
                write_request(process.stdin, command, source,
                    source_size=os.fstat(source.fileno()).st_size, max_input_bytes=budget.input_bytes)
                process.stdin.flush()
                code = _wait(process, stop, monotonic() + budget.seconds)
                return code, reply.result() if code == 0 and not stop.is_set() else None
            finally:
                # Also releases the host when input failed before the request
                # was issued. Its process and browser drain own cancellation.
                with suppress(OSError):
                    process.stdin.close()
                process.wait()


def run_pdf(directory, path, command, *, expected, budget, stop):
    if stop.is_set():
        raise OSError("PDF operation cancelled")
    if os.name != "nt":
        raise PdfRuntimeUnavailable("protected Windows PDF runtime unavailable")
    if _DRAIN_UNVERIFIED.is_set():
        raise PdfRuntimeUnavailable("previous PDF browser drain unverified")
    executable = verified_executable(directory)
    with open_pdf_input(path, expected=expected, max_bytes=budget.input_bytes) as (source, stream):
        if stop.is_set():
            raise OSError("PDF operation cancelled")
        profile = Path(mkdtemp(prefix="Jarvis-pdf-webview-"))
        code, result = _invoke(executable, profile, stream, command, budget, stop)
        # The native host explicitly waits for BrowserProcessExited before
        # returning 0 or 2. Unknown exit never triggers unsafe profile cleanup.
        if code == 3:
            _DRAIN_UNVERIFIED.set()
        if code in (0, 2):
            rmtree(profile)
        if code != 0 or result is None or stop.is_set():
            raise OSError("PDF result was not verified")
        return source, result
