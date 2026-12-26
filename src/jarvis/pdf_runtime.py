"""One native PDFium route through a dedicated, verified Windows PDF Job."""

from dataclasses import dataclass
from hashlib import file_digest
import json
import os
from pathlib import Path, PurePosixPath
from shutil import copytree
from time import monotonic

from .pdf_input import open_pdf_input
from .pdf_protocol import OCR_DIAGNOSTICS, read_response, write_request
from .pdf_sandbox import PdfJobTimeout, PdfSandboxError, run_pdf_job
from .pdf_sandbox_workspace import private_job


RUNTIME_DIR = "pdf-native-runtime"
RUNTIME_FILES = frozenset(("python.exe", "python314.dll", "python314.zip", "python314._pth",
    "pypdfium2_raw/pdfium.dll", "jarvis/pdf_native_worker.py", "jarvis/pdf_protocol.py"))
_MIB = 1 << 20
_NATIVE_RESERVE = 448 * _MIB
_OCR_MODEL = "ocr-tessdata/tur.traineddata"


class PdfRuntimeUnavailable(OSError):
    pass


@dataclass(frozen=True, slots=True)
class PdfBudget:
    input_bytes: int
    output_bytes: int
    pixels: int
    seconds: int
    memory_bytes: int

    @property
    def ocr_pixels(self):
        return max(0, (self.memory_bytes - _NATIVE_RESERVE) // 32)


def budget_for(ram_bytes):
    """Reserve half the live available RAM and leave room for native PDF objects."""
    # Keep the measured pilot admission floor until native-worker measurements replace it.
    memory = ram_bytes // 2 if type(ram_bytes) is int else 0
    remaining = memory - _NATIVE_RESERVE
    if remaining < _MIB:
        raise PdfRuntimeUnavailable("PDF worker capacity unavailable")
    return PdfBudget(min(remaining // 8, (1 << 31) - 1), min(remaining // 8, 8 * _MIB),
                     min(remaining // 32, 640 * 880), 40, memory)


def _digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _file_names(folder):
    names = set()
    for path in folder.rglob("*"):
        stat = path.lstat()
        if path.is_symlink() or getattr(stat, "st_file_attributes", 0) & 0x400:
            raise ValueError("unexpected PDF runtime link")
        if path.is_file():
            names.add(path.relative_to(folder).as_posix())
        elif not path.is_dir():
            raise ValueError("unexpected PDF runtime entry")
    return names


def verified_executable(directory):
    """Verify the full installed native worker, not just the PDFium DLL."""
    folder = Path(directory)
    try:
        if not folder.is_absolute() or folder.resolve(strict=True) != folder:
            raise ValueError("not the installed PDF runtime location")
        manifest = folder / "hashes.json"
        actual = _file_names(folder)
        if "hashes.json" not in actual or manifest.stat().st_size > 65536:
            raise ValueError("invalid PDF runtime manifest")
        hashes = json.loads(manifest.read_text(encoding="utf-8"))
        if type(hashes) is not dict or not RUNTIME_FILES <= hashes.keys() or set(hashes) != actual - {"hashes.json"}:
            raise ValueError("invalid PDF runtime inventory")
        for name, expected in hashes.items():
            endpoint = PurePosixPath(name)
            if any(p in ("", ".", "..") or ":" in p or "\\" in p for p in endpoint.parts):
                raise ValueError("invalid PDF runtime entry name")
            if _digest(folder.joinpath(*endpoint.parts)) != expected:
                raise ValueError("PDF runtime integrity mismatch")
    except (OSError, ValueError) as error:
        raise PdfRuntimeUnavailable("protected PDF runtime unavailable") from error
    return folder / "python.exe"


def _job_seconds(maximum, deadline):
    remaining = maximum if deadline is None else min(maximum, deadline - monotonic())
    if remaining <= 0:
        raise PdfJobTimeout("PDF work did not finish within admission")
    return remaining


def _ocr_output_limit(output, diagnostics, maximum, stop):
    if stop.is_set():
        return True
    if output.stat().st_size + diagnostics.stat().st_size > maximum:
        raise OSError("PDF worker output exceeds current capacity")
    return False


def run_pdf(directory, path, command, *, expected, budget, stop, expected_identity=None, deadline=None):
    if stop.is_set():
        raise OSError("PDF operation cancelled")
    if os.name != "nt":
        raise PdfRuntimeUnavailable("protected Windows PDF runtime unavailable")
    _job_seconds(budget.seconds, deadline)
    root = verified_executable(directory).parent
    manifest = _digest(root / "hashes.json")
    pixels = budget.pixels
    ocr = command.kind == "ocr_find"
    if ocr:
        if not (root / _OCR_MODEL).is_file() or not budget.ocr_pixels:
            raise PdfRuntimeUnavailable("protected OCR bundle or capacity unavailable")
        pixels = budget.ocr_pixels
    with open_pdf_input(path, expected=expected, expected_identity=expected_identity,
                        max_bytes=budget.input_bytes) as (source, stream):
        def stage(runtime):
            copytree(root, runtime, dirs_exist_ok=True)
            verified_executable(runtime)
            if _digest(runtime / "hashes.json") != manifest:
                raise PdfRuntimeUnavailable("PDF runtime changed during staging")

        def request(target):
            _job_seconds(budget.seconds, deadline)
            if stop.is_set():
                raise OSError("PDF operation cancelled")
            write_request(target, command, stream, source_size=os.fstat(stream.fileno()).st_size,
                          max_input_bytes=budget.input_bytes)

        try:
            with private_job(stage, request, ocr_diagnostics=ocr) as (runtime, job, output, profile):
                def stopping():
                    return (_ocr_output_limit(output, job / OCR_DIAGNOSTICS, budget.output_bytes + 4, stop)
                            if ocr else stop.is_set())

                arguments = ("-I", "-B", "-m", "jarvis.pdf_native_worker",
                             str(budget.input_bytes), str(budget.output_bytes), str(pixels))
                status = run_pdf_job(runtime / "python.exe", arguments, cwd=job,
                                     memory_bytes=budget.memory_bytes,
                                     timeout_seconds=_job_seconds(budget.seconds, deadline),
                                     profile=profile, stop=stopping)
                if status != 0 or stopping() or not 4 < output.stat().st_size <= budget.output_bytes + 4:
                    raise OSError("PDF result was not verified")
                with output.open("rb") as reply:
                    result = read_response(reply, command, max_result_bytes=budget.output_bytes,
                                           max_pixels=budget.pixels)
                    if reply.read(1):
                        raise OSError("unexpected second PDF response")
        except PdfSandboxError as exc:
            raise PdfRuntimeUnavailable("protected PDF worker unavailable") from exc
        if stop.is_set():
            raise OSError("PDF operation cancelled")
        return source, result
