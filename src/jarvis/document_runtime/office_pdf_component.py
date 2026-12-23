"""Optional pinned Office-to-PDF engine."""
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from stat import S_ISREG
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import fromstring
from zipfile import ZipFile

from jarvis.document_conversion import OFFICE_PDF_MAX_BYTES, OFFICE_PDF_SOURCE_MAX_BYTES
from jarvis.file_identity import FileObservationError
from jarvis.documents.structured_documents import StructuredLimits, _office_preflight
from jarvis.document_runtime.isolated_workspace import approved_directory

FILTERS = {".docx": "writer_pdf_Export", ".xlsx": "calc_pdf_Export"}


def _checked_copy(source, destination, expected, limit, *, exact_size=None):
    info = source.lstat()
    if (not S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
            or not 0 < info.st_size <= limit or (exact_size is not None and info.st_size != exact_size)):
        raise FileObservationError("office_component_invalid")
    h = sha256()
    with source.open("rb") as stream, destination.open("xb") as output:
        for block in iter(lambda: stream.read(1024**2), b""):
            limit -= len(block)
            if limit < 0:
                raise FileObservationError("office_component_invalid")
            h.update(block)
            output.write(block)
    if h.hexdigest() != expected:
        raise FileObservationError("office_component_mismatch")


# Exact bytes of the upstream browser engine used in the Windows 10 trial.
# The data and WASM files are pinned as delivered (Brotli encoded). Do not
# refresh from a floating URL at runtime or trust digests supplied by the user.
WASM_OFFICE_ASSETS = {
    "soffice.js": (858124, "5143e5354f470b87f86ba272bcfef857bd13e6f07b59666e48a7ccb89643cd77"),
    "soffice.wasm": (36279250, "a11808aaba3c9a4412a865bde645247fd9d0b262b5baa0680a9fced29a8656e4"),
    "soffice.data": (15891013, "9d3c1cf3c904ce570905052ba6844f3383fde93ad1267b65a3ae4b236db2fd05"),
    "soffice.data.js.metadata": (215180, "5d9d909d0b9b38443c0f19704032d0fc12d654f6c9c24c2c3b237739c4848ae3"),
    "assets/vendor/zetajs/zetaHelper.js": (9207, "c07abdbc0d210ac803823d002520fac20d34ff18f20cbd5a78d203b5c9901a96"),
    "assets/vendor/zetajs/zeta.js": (42946, "b70ee7022908822c512535bbf43c4e44c297acc364e7542abba0d3071f5f9bfd"),
}


@contextmanager
def verified_wasm_office_assets(source):
    """Stage only the fixed engine files; expose nothing until every byte checks."""
    with TemporaryDirectory(prefix="Jarvis-Office-WASM-") as directory:
        staged = Path(directory)
        try:
            source = approved_directory(source)
            for name, (size, digest) in WASM_OFFICE_ASSETS.items():
                leaf = source / name
                approved_directory(leaf.parent)
                target = staged / name
                target.parent.mkdir(parents=True, exist_ok=True)
                _checked_copy(leaf, target, digest, size, exact_size=size)
        except (OSError, ValueError) as exc:
            raise FileObservationError("office_wasm_unavailable") from exc
        yield staged


def _preflight(raw, suffix):
    if suffix not in FILTERS or not 0 < len(raw) <= OFFICE_PDF_SOURCE_MAX_BYTES:
        raise FileObservationError("office_pdf_input_invalid")
    _office_preflight(raw, StructuredLimits(16 * 1024**2, 512, 1, 1, 1))
    with ZipFile(BytesIO(raw)) as document:
        names = set(document.namelist())
        main = "word/document.xml" if suffix == ".docx" else "xl/workbook.xml"
        if main not in names or any(n.casefold().startswith(("xl/embeddings/", "xl/querytables/"))
                                    or n.casefold() == "xl/connections.xml" for n in names):
            raise FileObservationError("office_pdf_input_invalid")
        for name in names:
            if name.casefold().endswith(".rels"):
                if any((node.get("TargetMode") or "").strip().casefold() == "external"
                       for node in fromstring(document.read(name))):
                    raise FileObservationError("office_pdf_external_relationship")


def _installed_chromium():
    from ctypes import WinDLL, create_unicode_buffer

    shell = WinDLL("shell32")
    # Machine-installed binaries only, never PATH/cwd or the user profile.
    for folder_id, path in ((0x26, ("Google", "Chrome", "Application", "chrome.exe")),
                            (0x2A, ("Microsoft", "Edge", "Application", "msedge.exe"))):
        folder = create_unicode_buffer(260)
        if shell.SHGetFolderPathW(None, folder_id, None, 0, folder) != 0:
            continue
        candidate = Path(folder.value).joinpath(*path)
        try:
            approved_directory(candidate.parent)
            info = candidate.lstat()
            if S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400:
                return candidate
        except OSError:
            continue
    raise FileObservationError("office_wasm_browser_unavailable")


def _browser_profile_folders():
    from ctypes import WinDLL, create_unicode_buffer

    # Chromium needs genuine Windows folder identities to recognize that the
    # explicit scratch --user-data-dir is not its default. Only its child sees
    # these three paths; the Node parent and the other readers stay minimal.
    shell = WinDLL("shell32")
    paths = {}
    for name, number in (("LOCALAPPDATA", 28), ("APPDATA", 26), ("USERPROFILE", 40)):
        folder = create_unicode_buffer(260)
        if shell.SHGetFolderPathW(None, number, None, 0, folder) or not Path(folder.value).is_absolute():
            raise FileObservationError("office_wasm_browser_folders_unavailable")
        paths[name] = folder.value
    return paths


def render_wasm_office(guest, xlsx, engine, suffix, raw):
    """Validate Office input, then run one sealed-profile browser job and reopen its PDF."""
    from json import dumps

    from jarvis.file_documents import read_selected_bytes
    from jarvis.windows_file_handles import observe_read_candidate
    from jarvis.document_runtime.isolated_workspace import temporary_reader_scope
    from jarvis.document_runtime.wasm_preview_session import stage_selected_preview_runtime, verified_pdf_page_count
    from jarvis.document_runtime.windows_job import JobFailure, run_job

    _preflight(raw, suffix)
    try:
        browser = _installed_chromium()
        driver = Path(__file__).with_name("office_wasm_driver.cjs").resolve(strict=True)
        with (verified_wasm_office_assets(engine) as assets,
              temporary_reader_scope(lambda target: stage_selected_preview_runtime(
                  guest, target, xlsx_module=xlsx)) as (runtime, workspace, profile)):
            (workspace / "input.bin").write_bytes(raw)
            args = (str(driver), str(browser), str(assets), suffix,
                    dumps(tuple(WASM_OFFICE_ASSETS)), str(OFFICE_PDF_MAX_BYTES),
                    dumps(_browser_profile_folders()))
            if run_job(runtime / "node.exe", args, cwd=workspace, timeout_ms=55000,
                       memory_bytes=2560 * 1024**2, fresh_environment=True, process_limit=24):
                raise FileObservationError("office_wasm_conversion_failed")
            result = read_selected_bytes(observe_read_candidate(workspace / "result.pdf"),
                                         byte_budget=OFFICE_PDF_MAX_BYTES)
            if (not result.startswith(b"%PDF-")
                    or read_selected_bytes(observe_read_candidate(workspace / "input.bin"),
                                           byte_budget=OFFICE_PDF_SOURCE_MAX_BYTES) != raw):
                raise FileObservationError("office_pdf_output_invalid")
            verified_pdf_page_count(runtime / "node.exe", runtime, result, profile=profile, approved=workspace)
            return result
    except FileObservationError:
        raise
    except (OSError, ValueError, JobFailure) as exc:
        raise FileObservationError("office_wasm_conversion_failed") from exc
