"""Optional pinned Office-to-PDF tool for the offline developer Sandbox."""
from contextlib import contextmanager
from hashlib import file_digest, sha256
from io import BytesIO
from pathlib import Path
import os
from stat import S_ISREG
import subprocess
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import fromstring
from zipfile import ZipFile

from jarvis.document_conversion import OFFICE_PDF_MAX_BYTES, OFFICE_PDF_SOURCE_MAX_BYTES
from jarvis.file_documents import FileObservationError
from jarvis.structured_documents import StructuredLimits, _office_preflight
from probe_staging import approved_directory

ARCHIVE = "writer-engine.zip"
ARCHIVE_PIN = "f55f36318740174b4729144ddd2014ba9950d0921a460ad413ee1b54b4506c5f"
ARCHIVE_SIZE = 502_163_475
MOUNT = r"C:\JarvisOffice"
FILTERS = {".docx": "writer_pdf_Export", ".xlsx": "calc_pdf_Export"}
# Exact local runtime used in the fixture; do not redistribute with Jarvis.
RUNTIME = {
    "concrt140.dll": "8efda0374a4b4df975feeefbea3d86cafdd36802a0144c3d261295bd268071c7",
    "msvcp140.dll": "59d325227321d52b9a523ea401ce6787a5d59f78229a0ff3a6f124e5d3445685",
    "msvcp140_1.dll": "1c6522f4d005539109aa040f063659704bfda94a224142f50942573cfbcf7ec9",
    "msvcp140_2.dll": "56318c983acc3914f8523be61f6b1f1c91e6c1ae4b6c531169882aa59baaec6b",
    "vcruntime140.dll": "eb1ee979bf02324712346e5bdbfc59c785388bc50d18cc2688aae4b0734915a0",
    "vcruntime140_1.dll": "a14b4a42a2c6df04d6d53a8340816023d953406f7f3d94996c7cab30c414ff63",
}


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


def stage_office(archive, destination):
    archive = Path(archive)
    approved_directory(archive.parent)
    destination.mkdir()
    _checked_copy(archive, destination / ARCHIVE, ARCHIVE_PIN, ARCHIVE_SIZE, exact_size=ARCHIVE_SIZE)
    system = Path(os.environ["SystemRoot"]) / "System32"
    for name, pin in RUNTIME.items():
        _checked_copy(system / name, destination / name, pin, 2 * 1024**2)


def _engine(lab):
    mount = Path(MOUNT)
    archive = mount / ARCHIVE
    # Recheck the fixed, previously inventoried image in the read-only mapping.
    if archive.stat().st_size != ARCHIVE_SIZE:
        raise FileObservationError("office_component_invalid")
    with archive.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != ARCHIVE_PIN:
            raise FileObservationError("office_component_mismatch")
    image, complete = lab / "office-engine", lab / "office-engine.ready"
    program = image / "program"
    if not complete.is_file():
        image.mkdir()
        tar = Path(os.environ["SystemRoot"]) / "System32" / "tar.exe"
        subprocess.run([str(tar), "-xf", str(archive), "-C", str(image)], check=True,
                       timeout=60, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        for name, pin in RUNTIME.items():
            _checked_copy(mount / name, program / name, pin, 2 * 1024**2)
        if not (program / "soffice.com").is_file() or not (image / "share").is_dir():
            raise FileObservationError("office_component_incomplete")
        complete.touch(exist_ok=False)
    return program / "soffice.com"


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


def render_office(lab, suffix, raw):
    _preflight(raw, suffix)
    from wasm_preview_session import office_pdf_page_count

    executable = _engine(lab)
    with TemporaryDirectory(prefix="office-", dir=lab) as directory:
        work = Path(directory)
        source = work / ("selected" + suffix)
        source.write_bytes(raw)
        profile = work / "profile"
        (profile / "user").mkdir(parents=True)
        (profile / "user" / "registrymodifications.xcu").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<oor:items xmlns:oor="http://openoffice.org/2001/registry">'
            '<item oor:path="/org.openoffice.Office.Common/Security/Scripting">'
            '<prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>'
            '</item></oor:items>', encoding="utf-8")
        subprocess.run([str(executable), "-env:UserInstallation=" + profile.as_uri(), "--headless",
                        "--norestore", "--convert-to", "pdf:" + FILTERS[suffix],
                        "--outdir", str(work), str(source)], cwd=work, check=True, timeout=35,
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        with (work / "selected.pdf").open("rb") as output:
            payload = output.read(OFFICE_PDF_MAX_BYTES + 1)
        if not 16 <= len(payload) <= OFFICE_PDF_MAX_BYTES or source.read_bytes() != raw:
            raise FileObservationError("office_pdf_output_invalid")
        office_pdf_page_count(lab, payload)
        return payload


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
    from jarvis.windows_file_effects import observe_read_candidate
    from probe_staging import temporary_reader_scope
    from wasm_preview_session import stage_selected_preview_runtime, verified_pdf_page_count
    from windows_job_probe import JobFailure, run_job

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
