"""Opt-in document fixture transport for a pre-provisioned, network-off WSB.

Only generated fixtures may use this lab adapter. No normal Jarvis startup
integration, session provisioning, or unprotected fallback lives here.
"""
from base64 import b64encode
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from functools import partial
import json
from pathlib import Path
import re
import subprocess
import sys
from threading import Lock
from time import monotonic
from typing import Callable
from uuid import UUID, uuid4

from codec_protocol import ProbeProtocolError, decode_raster_response, decode_response, digest, encode_response
from probe_staging import approved_directory
from wasm_preview_session import (PDF_FULL_OCR_INPUT_BUDGET, PDF_SEARCH_INPUT_BUDGET, PDF_SEARCH_PAGE_LIMIT,
                                  NODE_SHA256 as NODE_SHA, _column_label, parse_pdf_search_result,
                                  pdf_search_query_bytes, render_pdf_search_result, parse_pdf_index_result)
from jarvis.document_conversion import (EXPORT_MAX_BYTES, OFFICE_PDF_MAX_BYTES, OFFICE_PDF_SOURCE_MAX_BYTES,
                                        OFFICE_PDF_SUFFIXES, PDF_PNG_MAX_BYTES, PDF_PNG_MAX_PIXELS,
                                        PDF_PNG_SOURCE_MAX_BYTES, PdfEditableDocx, PdfTableWorkbook)
from jarvis.file_documents import (DocumentIsolationUnavailable, FileObservationError, LocalStructuredPreview,
                                   PDF_INDEX_RECEIPT_BYTES, PDF_INDEX_TEXT_BYTES, SourceValue, read_selected_bytes,
                                   checked_pdf_index_pages, ocr_search_key)
from jarvis.image_pdf import IMAGE_INPUT_MAX_BYTES, IMAGE_PDF_MAX_BYTES, IMAGE_PDF_MAX_PIXELS, IMAGE_SUFFIXES
from jarvis.windows_file_effects import observe_read_candidate

INPUT = r"C:\JarvisBridgeIn"
RECEIPT = r"C:\JarvisReceipt"
LAB = r"C:\JarvisLab"
INPUT_LIMIT = 64 * 1024
OUTPUT_LIMIT = 16 * 1024
FULL_OCR_SECONDS = 480
FORMATS = (".pdf", ".docx", ".xlsx")
PROOF = "network_off_readonly_input"


# Query the same Windows providers directly in each fresh guest process.
# A failed query is not evidence of an offline guest.
NETWORK_OFF_GUARD = """
try {
    $namespace = 'root/StandardCimv2'
    $adapters = @(Get-CimInstance -Namespace $namespace -ClassName MSFT_NetAdapter -Property InterfaceOperationalStatus -ErrorAction Stop)
    $routes = @(Get-CimInstance -Namespace $namespace -ClassName MSFT_NetRoute -Property DestinationPrefix -ErrorAction Stop)
    $addresses = @(Get-CimInstance -Namespace $namespace -ClassName MSFT_NetIPAddress -Property IPAddress -ErrorAction Stop)
    if (@($adapters | Where-Object {$null -eq $_.InterfaceOperationalStatus -or $_.InterfaceOperationalStatus -eq 1}).Count -or
        @($routes | Where-Object {!$_.DestinationPrefix -or $_.DestinationPrefix -in @('0.0.0.0/0','::/0')}).Count -or
        @($addresses | Where-Object {$_.IPAddress -notin @('127.0.0.1','::1')}).Count) { exit 82 }
} catch { exit 82 }
"""


class SandboxNetworkIsolationLost(DocumentIsolationUnavailable):
    """Windows did not verify isolation; stop this document session."""


def request_target(suffix, target):
    """Return only the requested coordinates and their original location."""
    if suffix == ".docx" and target is None:
        return {}, None
    if suffix == ".pdf" and type(target) is int and 1 <= target <= 100:
        return {"page": target}, f"page:{target}"
    if suffix == ".xlsx" and type(target) is str and len(target) <= 44:
        sheet, sep, cell = target.rpartition("!")
        match = re.fullmatch(r"([A-Za-z]{1,3})([1-9][0-9]{0,6})", cell)
        if sep and 1 <= len(sheet) <= 31 and sheet.isprintable() and match:
            label, row = match.group(1).upper(), int(match.group(2))
            col = 0
            for char in label:
                col = col * 26 + ord(char) - ord("A") + 1
            if row <= 1048576 and col <= 16384:
                return {"sheet": sheet, "range": (row, col, row, col)}, f"{sheet}!{label}{row}"
    raise FileObservationError("sandbox_document_target_required")


def tk_fixture_target(root, path):
    from tkinter import simpledialog

    if path.suffix.casefold() == ".pdf":
        return simpledialog.askinteger("PDF sayfas\u0131", "Hangi sayfa? (1-100)",
                                       minvalue=1, maxvalue=100, parent=root)
    return simpledialog.askstring("Excel h\u00fccresi", "Sayfa ad\u0131 ve h\u00fccre (\u00f6r. Energy!D7):",
                                  parent=root)


@dataclass(frozen=True, slots=True)
class SandboxFixturePreview(LocalStructuredPreview):
    bind_target: Callable | None = None
    ocr_index_available: bool = True
    workbook_cells: Callable | None = None
    pdf_raster: Callable | None = None
    image_pdf: Callable | None = None
    pdf_docx: Callable | None = None
    pdf_table: Callable | None = None
    office_pdf: dict | None = None

    def supports(self, path):
        return Path(path).suffix.casefold() in FORMATS

    def select(self, path):
        selected = super(SandboxFixturePreview, self).select(path)
        if self.bind_target is None:
            return selected
        decode = self.bind_target(selected.source.path)
        return replace(selected, reader=replace(self, decode=decode, bind_target=None))


def parse_receipt(raw, data, nonce, *, location=None):
    rows, flags = decode_response(raw, source_digest=digest(data), output_budget=OUTPUT_LIMIT,
                                  value_budget=32, character_budget=8192)
    if flags != [PROOF, nonce]:
        raise FileObservationError("sandbox_receipt_unbound")
    if location is not None and any(row["location"] != location for row in rows):
        raise FileObservationError("sandbox_result_wrong_location")
    return tuple(SourceValue(**row) for row in rows)


def parse_workbook_receipt(raw, data, nonce):
    rows, flags = decode_response(raw, source_digest=digest(data), output_budget=OUTPUT_LIMIT,
                                  value_budget=512, character_budget=8192)
    if flags != [PROOF, nonce, "workbook_cells"]:
        raise FileObservationError("sandbox_receipt_unbound")
    return tuple(SourceValue(**row) for row in rows)


def parse_index_receipt(raw, data, nonce):
    rows, flags = decode_response(raw, source_digest=digest(data), output_budget=PDF_INDEX_RECEIPT_BYTES,
                                  value_budget=200, character_budget=PDF_INDEX_TEXT_BYTES)
    if flags[:2] != [PROOF, nonce]:
        raise FileObservationError("sandbox_receipt_unbound")
    return parse_pdf_index_result(rows, flags[2:])


def parse_search_receipt(raw, data, nonce, query):
    rows, flags = decode_response(raw, source_digest=digest(data), output_budget=OUTPUT_LIMIT,
                                  value_budget=12, character_budget=8192, allow_empty=True)
    if flags[:2] != [PROOF, nonce]:
        raise FileObservationError("sandbox_receipt_unbound")
    if isinstance(query, (list, tuple)):
        from wasm_preview_session import parse_pdf_alternatives_result
        return parse_pdf_alternatives_result(rows, flags[2:], query)
    return parse_pdf_search_result(rows, flags[2:], query)


def _guarded_guest_command(nonce):
    if not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise ValueError("invalid_sandbox_nonce")
    # Only the random request ID enters this fixed command; no document data,
    # name, format or selector is interpolated as executable text.
    script = f"""
$ErrorActionPreference='Stop'
$m=[IO.File]::ReadAllText('{RECEIPT}\\guest.json')|ConvertFrom-Json
if($m.guestBooted -ne $true -or $m.admin -ne $true){{exit 81}}
{NETWORK_OFF_GUARD}
$env:PYTHONPATH='{LAB}\\src;{LAB}\\scripts\\document_preparation'
& '{LAB}\\py\\python.exe' -B '{INPUT}\\sandbox_preview_bridge.py' --guest '{nonce}'
exit $LASTEXITCODE
"""
    token = b64encode(script.encode("utf-16-le")).decode("ascii")
    return f"powershell.exe -NoProfile -NonInteractive -EncodedCommand {token}"


def _invoke(cli, args, *, timeout=15, tick=None):
    command = [str(cli), *args, "--raw"]
    if tick is None:
        result = subprocess.run(command, capture_output=True, timeout=timeout,
                                creationflags=subprocess.CREATE_NO_WINDOW, check=False)
        code, output = result.returncode, result.stdout
    else:
        deadline = monotonic() + timeout
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              creationflags=subprocess.CREATE_NO_WINDOW) as process:
            try:
                while True:
                    tick()
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    try:
                        output, _ = process.communicate(timeout=min(remaining, 0.25))
                        break
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
            code = process.returncode
    if code != 0 or not 1 <= len(output) <= 65536:
        raise FileObservationError("sandbox_cli_failed")
    envelope = json.loads(output.decode("utf-8-sig"))
    if not isinstance(envelope, dict):
        raise FileObservationError("sandbox_cli_failed")
    return envelope


def sandbox_fixture_preview(cli, sandbox_id, inbox, outbox, *, choose_target):
    return fixture_preview(choose_target, sandbox_fixture_transport(cli, sandbox_id, inbox, outbox))


def fixture_input_budget(suffix, coordinates):
    if "pdf_index" in coordinates:
        if suffix != ".pdf" or set(coordinates) != {"pdf_index"} or coordinates["pdf_index"] is not True:
            raise FileObservationError("invalid_sandbox_pdf_index_operation")
        return PDF_SEARCH_INPUT_BUDGET
    if "office_pdf" in coordinates:
        if suffix not in OFFICE_PDF_SUFFIXES or set(coordinates) != {"office_pdf"} or coordinates["office_pdf"] is not True:
            raise FileObservationError("invalid_sandbox_office_pdf_operation")
        return OFFICE_PDF_SOURCE_MAX_BYTES
    if "pdf_table" in coordinates:
        table = coordinates["pdf_table"]
        if (suffix != ".pdf" or set(coordinates) != {"pdf_table"} or type(table) is not list or len(table) != 2
                or any(type(value) is not int or not 1 <= value <= limit for value, limit in zip(table, (PDF_SEARCH_PAGE_LIMIT, 16)))):
            raise FileObservationError("invalid_sandbox_pdf_table_operation")
        return PDF_PNG_SOURCE_MAX_BYTES
    if "pdf_docx" in coordinates:
        if suffix != ".pdf" or set(coordinates) != {"pdf_docx"} or coordinates["pdf_docx"] is not True:
            raise FileObservationError("invalid_sandbox_pdf_docx_operation")
        return PDF_PNG_SOURCE_MAX_BYTES
    if "image_pdf" in coordinates:
        if suffix not in IMAGE_SUFFIXES or coordinates.keys() != {"image_pdf"} or coordinates["image_pdf"] is not True:
            raise FileObservationError("invalid_sandbox_image_pdf_operation")
        return IMAGE_INPUT_MAX_BYTES
    if suffix in IMAGE_SUFFIXES:
        raise FileObservationError("invalid_sandbox_image_pdf_operation")
    if "raster_page" in coordinates:
        page = coordinates["raster_page"]
        if suffix != ".pdf" or set(coordinates) != {"raster_page"} or type(page) is not int or not 1 <= page <= 100:
            raise FileObservationError("invalid_sandbox_pdf_raster_operation")
        return PDF_PNG_SOURCE_MAX_BYTES
    if "workbook_cells" in coordinates:
        if suffix != ".xlsx" or set(coordinates) != {"workbook_cells"} or coordinates["workbook_cells"] is not True:
            raise FileObservationError("invalid_sandbox_workbook_operation")
        return INPUT_LIMIT
    if "query" not in coordinates:
        if "ocr_pages" in coordinates:
            raise FileObservationError("invalid_ocr_index_pages")
        return INPUT_LIMIT
    if (suffix != ".pdf" or set(coordinates) not in ({"query"}, {"query", "full_ocr"}, {"query", "native_only"},
                                                                 {"query", "full_ocr", "full_index"}, {"query", "full_ocr", "ocr_pages"})
            or any(coordinates[key] is not True for key in ("full_ocr", "native_only", "full_index") if key in coordinates)):
        raise FileObservationError("invalid_pdf_search_target")
    if "ocr_pages" in coordinates:
        pages = coordinates["ocr_pages"]
        if (type(pages) is not list or not 1 <= len(pages) <= PDF_SEARCH_PAGE_LIMIT
                or any(type(page) is not int or not 1 <= page <= PDF_SEARCH_PAGE_LIMIT for page in pages)
                or pages != sorted(set(pages))):
            raise FileObservationError("invalid_ocr_index_pages")
    if isinstance(coordinates["query"], (tuple, list)):
        if coordinates.get("native_only") is not True:
            raise FileObservationError("invalid_pdf_search_target")
        from wasm_preview_session import pdf_search_alternatives_bytes
        pdf_search_alternatives_bytes(coordinates["query"])
    else:
        pdf_search_query_bytes(coordinates["query"])
    return PDF_FULL_OCR_INPUT_BUDGET if coordinates.get('full_ocr') is True else PDF_SEARCH_INPUT_BUDGET


def sandbox_fixture_transport(cli, sandbox_id, inbox, outbox):
    """Bind the existing read path to only the explicitly provisioned lab VM."""
    if sys.platform != "win32":
        raise FileObservationError("sandbox_windows_required")
    cli, inbox, outbox = map(Path, (cli, inbox, outbox))
    if (not all(p.is_absolute() for p in (cli, inbox, outbox))
            or cli.name.casefold() != "wsb.exe" or inbox == outbox
            or inbox.is_relative_to(outbox) or outbox.is_relative_to(inbox)):
        raise FileObservationError("invalid_sandbox_fixture_paths")
    inbox, outbox = map(approved_directory, (inbox, outbox))
    sandbox_id = str(UUID(sandbox_id))
    lock = Lock()

    def decode(suffix, data, coordinates, location, *, cancelled=None, progress=None):
        if suffix not in (*FORMATS, *IMAGE_SUFFIXES) or type(data) is not bytes or not 1 <= len(data) <= fixture_input_budget(suffix, coordinates):
            raise FileObservationError("invalid_sandbox_fixture_input")
        nonce = uuid4().hex
        request = inbox / (nonce + ".json")
        source = inbox / (nonce + ".bin")
        receipt = outbox / (nonce + ".json")
        image = outbox / (nonce + ".png")
        image_pdf = outbox / (nonce + ".pdf")
        export_operation = next((key for key in ("pdf_docx", "pdf_table", "office_pdf") if key in coordinates), None)
        export = outbox / (nonce + ".office")
        full = coordinates.get("full_ocr") is True
        full_index = coordinates.get("full_index") is True
        ocr_index = outbox / (nonce + ".index")
        stop = inbox / (nonce + ".stop")
        progress_file = outbox / (nonce + ".progress")
        progress_tmp = outbox / (nonce + ".progress.tmp")
        last_progress = None
        sent_stop = False

        def tick():
            nonlocal last_progress, sent_stop
            if not sent_stop and cancelled is not None and cancelled():
                with stop.open("xb"):
                    pass
                sent_stop = True
            if progress is None:
                return
            try:
                raw = read_selected_bytes(observe_read_candidate(progress_file), byte_budget=16)
            except (FileObservationError, OSError):
                return
            if not re.fullmatch(rb"[0-9]{1,3}/[0-9]{1,3}", raw):
                return
            done, total = map(int, raw.split(b"/"))
            if (0 <= done <= total <= PDF_SEARCH_PAGE_LIMIT and total > 0
                    and (last_progress is None or last_progress[0] < done and last_progress[1] == total)):
                last_progress = done, total
                progress(done, total)

        with lock:
            owned = []
            try:
                listed = _invoke(cli, ["list"]).get("WindowsSandboxEnvironments")
                if listed != [{"Id": sandbox_id}]:
                    raise FileObservationError("sandbox_fixture_not_current")
                if receipt.exists() or image.exists() or image_pdf.exists() or export.exists():
                    raise FileObservationError("sandbox_receipt_already_exists")
                with source.open("xb") as f:
                    owned.append(source)
                    f.write(data)
                with request.open("x", encoding="utf-8") as f:
                    owned.append(request)
                    json.dump({"suffix": suffix, "sha256": digest(data), **coordinates}, f, ensure_ascii=True)
                owned.append(receipt)
                if "raster_page" in coordinates:
                    owned.append(image)
                if "image_pdf" in coordinates:
                    owned.append(image_pdf)
                if export_operation is not None:
                    owned.append(export)
                if full:
                    scan_files = (stop, progress_file, progress_tmp) + ((ocr_index,) if full_index else ())
                    if any(leaf.exists() for leaf in scan_files):
                        raise FileObservationError("sandbox_receipt_already_exists")
                    owned.extend(scan_files)
                outcome = _invoke(cli, ["exec", "--id", sandbox_id, "--run-as", "ExistingLogin",
                                        "--command", _guarded_guest_command(nonce)],
                                  timeout=(FULL_OCR_SECONDS + 25 if full else 103 if export_operation == "office_pdf"
                                           else 32 if "query" in coordinates or "pdf_index" in coordinates or export_operation else 15),
                                  **({"tick": tick} if full else {}))
                code = outcome.get("ExitCode")
                if type(code) is int and code == 82:
                    raise SandboxNetworkIsolationLost("sandbox_network_not_isolated")
                if type(code) is not int or code != 0:
                    raise FileObservationError("sandbox_fixture_failed")
                indexing = coordinates.get("pdf_index") is True
                raw = read_selected_bytes(observe_read_candidate(receipt),
                                          byte_budget=PDF_INDEX_RECEIPT_BYTES if indexing else OUTPUT_LIMIT)
                if indexing:
                    return parse_index_receipt(raw, data, nonce)
                if "query" in coordinates:
                    result = parse_search_receipt(raw, data, nonce, coordinates["query"])
                    if full_index:
                        pages = ()
                        if ocr_index.exists() and not result.unsearched_pages:
                            try:
                                read = read_selected_bytes(observe_read_candidate(ocr_index),
                                                           byte_budget=PDF_INDEX_RECEIPT_BYTES)
                                candidate = parse_index_receipt(read, data, nonce)
                                if len(candidate) == result.page_count:
                                    pages = candidate
                            except (FileObservationError, ProbeProtocolError, OSError):
                                pass
                        return result, pages
                    return result
                if "image_pdf" in coordinates:
                    from jarvis.image_pdf import ImagePdf

                    identity = digest(data)
                    rows, flags = decode_response(raw, source_digest=identity, output_budget=OUTPUT_LIMIT,
                                                  value_budget=1, character_budget=4096)
                    if flags != [PROOF, nonce, "image_pdf"] or rows[0]["location"] != "image:1" or rows[0]["kind"] != "text":
                        raise FileObservationError("sandbox_receipt_unbound")
                    pdf = read_selected_bytes(observe_read_candidate(image_pdf), byte_budget=IMAGE_PDF_MAX_BYTES)
                    meta = json.loads(rows[0]["text"])
                    if (type(meta) is not dict or set(meta) != {"width", "height", "pdf_sha256"}
                            or any(type(meta[k]) is not int or meta[k] <= 0 for k in ("width", "height"))
                            or meta["width"] * meta["height"] > IMAGE_PDF_MAX_PIXELS
                            or meta["pdf_sha256"] != digest(pdf)
                            or not pdf.startswith(b"%PDF-1.4") or not pdf.endswith(b"%%EOF\n")):
                        raise FileObservationError("sandbox_image_pdf_receipt_invalid")
                    return ImagePdf(identity, meta["width"], meta["height"], pdf)
                if "raster_page" in coordinates:
                    page = coordinates["raster_page"]
                    rows, flags = decode_response(raw, source_digest=digest(data), output_budget=OUTPUT_LIMIT,
                                                  value_budget=1, character_budget=4096)
                    if flags != [PROOF, nonce, "pdf_raster"] or rows[0]["location"] != f"page:{page}" or rows[0]["kind"] != "text":
                        raise FileObservationError("sandbox_receipt_unbound")
                    png = read_selected_bytes(observe_read_candidate(image), byte_budget=PDF_PNG_MAX_BYTES)
                    w, h = decode_raster_response(rows[0]["text"].encode("utf-8"), png, source_digest=digest(data),
                                                  page=page, pixel_budget=PDF_PNG_MAX_PIXELS, png_budget=PDF_PNG_MAX_BYTES)
                    return w, h, png
                if export_operation is not None:
                    identity = digest(data)
                    table = coordinates.get("pdf_table")
                    location = suffix if export_operation == "office_pdf" else f"page:{table[0]}:table:{table[1]}" if table else "document"
                    rows, flags = decode_response(raw, source_digest=identity, output_budget=OUTPUT_LIMIT,
                                                  value_budget=1, character_budget=64)
                    budget = OFFICE_PDF_MAX_BYTES if export_operation == "office_pdf" else EXPORT_MAX_BYTES
                    payload = read_selected_bytes(observe_read_candidate(export), byte_budget=budget)
                    signature = b"%PDF-" if export_operation == "office_pdf" else bytes.fromhex("504b0304")
                    if (flags != [PROOF, nonce, export_operation]
                            or rows != [{"location": location, "kind": "text", "text": digest(payload)}]
                            or not payload.startswith(signature)):
                        raise FileObservationError("sandbox_pdf_export_receipt_invalid")
                    if export_operation == "office_pdf":
                        return payload
                    return PdfTableWorkbook(*table, identity, payload) if table else PdfEditableDocx(identity, payload)
                if "workbook_cells" in coordinates:
                    return parse_workbook_receipt(raw, data, nonce)
                return parse_receipt(raw, data, nonce, location=location)
            except FileObservationError:
                raise
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                raise FileObservationError("sandbox_fixture_failed") from exc
            finally:
                for leaf in reversed(owned):
                    leaf.unlink(missing_ok=True)

    return decode


@contextmanager
def isolated_selected_reader(guest, *, xlsx_module=None):
    from probe_staging import temporary_reader_scope
    from wasm_preview_session import stage_selected_preview_runtime

    try:
        with temporary_reader_scope(lambda target: stage_selected_preview_runtime(guest, target, xlsx_module=xlsx_module)) as scope:
            runtime, workspace, profile = scope
            yield protected_selected_decode(runtime / "node.exe", runtime, profile=profile, staging=workspace,
                                           guest_assets=Path(guest) / "assets")
    except FileObservationError:
        raise
    except (OSError, ValueError) as exc:
        raise DocumentIsolationUnavailable("selected_preview_isolation_unavailable") from exc


_WRITE_PDF_TABLE = """
import json
from pathlib import Path
import sys

source = Path(sys.argv[1])
sys.path[:0] = [str(source / "src"), str(source / "scripts/document_preparation")]
from pdf_editable_docx_codec import _write_workbook

with open("table.json", encoding="utf-8") as stream:
    grid, page, table = json.load(stream)
with open("result.xlsx", "xb") as stream:
    stream.write(_write_workbook(grid, page, table))
"""


def _stage_verified_workbook_runtime(guest, expected_digest, target):
    from sandbox_fixture_lifecycle import _stage_verified_package
    from zipfile import ZipFile

    snapshot = target / "verified"
    _stage_verified_package(guest, snapshot, expected_digest)
    # This archive belongs to the pinned runtime, not to the user document.
    with ZipFile(snapshot / "source.zip") as archive:
        archive.extractall(target / "source")
    return snapshot


def isolated_workbook_cells(guest, expected_digest, data):
    from probe_staging import temporary_reader_scope
    from windows_job_probe import JobFailure, run_job

    if type(data) is not bytes or not 1 <= len(data) <= INPUT_LIMIT:
        raise FileObservationError("invalid_workbook_input")
    identity = digest(data)
    request = {"operation": "decode", "suffix": ".xlsx", "source_sha256": identity,
               "input_bytes": len(data), "output_budget": OUTPUT_LIMIT,
               "limits": {"expanded_bytes": 4000000, "entries": 512,
                          "values": 8192, "characters": 65536, "pages": 8}}

    def stage(target):
        _stage_verified_workbook_runtime(guest, expected_digest, target)

    try:
        with temporary_reader_scope(stage) as (runtime, workspace, profile):
            with (workspace / "input.bin").open("xb") as out:
                out.write(data)
            with (workspace / "request.json").open("x", encoding="utf-8") as out:
                json.dump(request, out)
            script = runtime / "source/scripts/document_preparation/probe_codec.py"
            args = ("-I", "-B", str(script), "--child", str(workspace))
            if run_job(runtime / "verified/py/python.exe", args, cwd=workspace,
                       memory_bytes=512 * 1024 * 1024, timeout_ms=5000,
                       appcontainer_profile=profile, fresh_environment=True) != 0:
                raise FileObservationError("workbook_codec_failed")
            response = read_selected_bytes(observe_read_candidate(workspace / "result.json"),
                                           byte_budget=OUTPUT_LIMIT)
            rows, _ = decode_response(response, source_digest=identity, output_budget=OUTPUT_LIMIT,
                                      value_budget=512, character_budget=8192)
            return tuple(SourceValue(**row) for row in rows)
    except (OSError, ValueError, JobFailure, ProbeProtocolError) as exc:
        raise FileObservationError("workbook_codec_failed") from exc


def isolated_pdf_table(guest, expected_digest, xlsx_module, data, page, table):
    """Feed only checked cell text to the verified bundled writer in a second bounded job."""
    from pdf_editable_docx_codec import _checked_pages, _table_grid
    from probe_staging import staging_directory, temporary_reader_scope
    from wasm_preview_session import stage_selected_preview_runtime, verified_pdf_geometry
    from windows_job_probe import JobFailure, run_job

    if (type(page) is not int or not 1 <= page <= PDF_SEARCH_PAGE_LIMIT
            or type(table) is not int or not 1 <= table <= 16):
        raise FileObservationError("invalid_pdf_table_request")

    def stage(target):
        snapshot = _stage_verified_workbook_runtime(guest, expected_digest, target)
        preview = target / "preview"
        preview.mkdir()
        stage_selected_preview_runtime(snapshot, preview, xlsx_module=xlsx_module)

    try:
        with temporary_reader_scope(stage) as (runtime, workspace, profile):
            preview = runtime / "preview"
            layout = verified_pdf_geometry(preview / "node.exe", preview, data, page,
                                           profile=profile, approved=workspace)
            grid = _table_grid(_checked_pages(layout, page)[0], table)
            with staging_directory(profile, workspace) as writable:
                with (writable / "table.json").open("x", encoding="utf-8") as stream:
                    json.dump((grid, page, table), stream, ensure_ascii=False)
                args = ("-I", "-B", "-c", _WRITE_PDF_TABLE, str(runtime / "source"))
                if run_job(runtime / "verified/py/python.exe", args, cwd=writable,
                           memory_bytes=192 * 1024 * 1024, timeout_ms=10000, fresh_environment=True,
                           appcontainer_profile=profile) != 0:
                    raise FileObservationError("pdf_table_writer_failed")
                payload = read_selected_bytes(observe_read_candidate(writable / "result.xlsx"),
                                              byte_budget=EXPORT_MAX_BYTES)
            if not payload.startswith(b"PK\x03\x04"):
                raise FileObservationError("invalid_pdf_table_workbook")
            return PdfTableWorkbook(page, table, digest(data), payload)
    except (OSError, ValueError, JobFailure, ProbeProtocolError) as exc:
        raise FileObservationError("pdf_table_conversion_failed") from exc


def protected_selected_decode(node, assets, *, profile, staging, guest_assets=None):
    """Send only selected reads or a single PDF raster to the pinned worker."""
    from wasm_preview_session import (DOCX_LOCATION, _preview_rows, parse_pdf_alternatives_result,
                                      parse_pdf_index_result, parse_pdf_search_result, pdf_index_rows,
                                      pdf_range_text, pdf_search_alternatives_rows, pdf_search_rows)

    if not profile or staging is None:
        raise DocumentIsolationUnavailable("selected_preview_isolation_required")

    def decode(suffix, data, coordinates, location):
        if suffix == ".pdf" and ("query" in coordinates or "pdf_index" in coordinates):
            reader = dict(appcontainer_profile=profile, approved_root=staging)
            if location is None and coordinates == {"pdf_index": True} and coordinates["pdf_index"] is True:
                return parse_pdf_index_result(*pdf_index_rows(node, assets, data, **reader))
            if location is not None or set(coordinates) != {"query", "native_only"} or coordinates["native_only"] is not True:
                raise FileObservationError("invalid_pdf_folder_request")
            query = coordinates["query"]
            if isinstance(query, tuple):
                rows, flags = pdf_search_alternatives_rows(node, assets, data, query, **reader)
                return parse_pdf_alternatives_result(rows, flags, query)
            rows, flags = pdf_search_rows(node, assets, data, query, **reader)
            return parse_pdf_search_result(rows, flags, query)
        if suffix == ".pdf" and "text_range" in coordinates:
            pages = coordinates["text_range"]
            if (set(coordinates) != {"text_range"} or location is not None
                    or type(pages) is not tuple or len(pages) != 2):
                raise FileObservationError("invalid_pdf_text_range")
            return pdf_range_text(node, assets, data, *pages, profile=profile, approved=staging)
        if suffix in IMAGE_SUFFIXES and "image_pdf" in coordinates:
            from image_pdf_component import convert_verified_image
            from windows_job_probe import JobFailure

            if (set(coordinates) != {"image_pdf"} or coordinates["image_pdf"] is not True
                    or location is not None or guest_assets is None):
                raise FileObservationError("invalid_image_pdf_request")
            try:
                return convert_verified_image(node, assets, guest_assets / "jimp-browser.mjs", data, suffix,
                                              profile=profile, approved=staging)
            except (OSError, ValueError, JobFailure, ProbeProtocolError) as exc:
                raise FileObservationError("image_pdf_conversion_failed") from exc
        if suffix == ".pdf" and "pdf_docx" in coordinates:
            from pdf_editable_docx_codec import convert_verified_pdf_docx
            from windows_job_probe import JobFailure

            if (set(coordinates) != {"pdf_docx"} or coordinates["pdf_docx"] is not True
                    or location is not None or guest_assets is None):
                raise FileObservationError("invalid_pdf_docx_request")
            try:
                payload = convert_verified_pdf_docx(node, assets, guest_assets, data,
                                                     profile=profile, approved=staging)
                return PdfEditableDocx(digest(data), payload)
            except (OSError, ValueError, JobFailure, ProbeProtocolError) as exc:
                raise FileObservationError("pdf_docx_conversion_failed") from exc
        if suffix == ".pdf" and "raster_page" in coordinates:
            page = coordinates["raster_page"]
            if (set(coordinates) != {"raster_page"} or location is not None
                    or type(page) is not int or not 1 <= page <= 100
                    or type(data) is not bytes or not 1 <= len(data) <= PDF_PNG_SOURCE_MAX_BYTES):
                raise FileObservationError("invalid_pdf_raster_request")
            try:
                return _preview_rows(node, assets, "pdf", data, (str(page), "page"), raster=True,
                                     appcontainer_profile=profile, approved_root=staging)
            except ProbeProtocolError as exc:
                raise FileObservationError("pdf_raster_failed") from exc
        if type(data) is not bytes or not 1 <= len(data) <= INPUT_LIMIT:
            raise FileObservationError("invalid_preview_input")
        if suffix == ".pdf":
            target = coordinates.get("page")
        elif suffix == ".xlsx":
            target = location
        elif suffix == ".docx":
            target = None
        else:
            raise FileObservationError("unsupported_preview_format")
        if request_target(suffix, target) != (coordinates, location):
            raise FileObservationError("preview_source_mismatch")
        if suffix == ".pdf":
            selectors = (str(target),)
        elif suffix == ".xlsx":
            selectors = (coordinates["sheet"], *map(str, coordinates["range"]))
        else:
            selectors = ()
        rows, flags = _preview_rows(node, assets, suffix[1:], data, selectors,
                                    appcontainer_profile=profile, approved_root=staging)
        if flags == ["pdf_selected_page_no_text"] and suffix == ".pdf":
            raise FileObservationError("pdf_preview_text_unavailable")
        expected_flags = ["docx_body_paragraphs_and_tables_only"] if suffix == ".docx" else []
        if flags != expected_flags or not rows or (location is not None and len(rows) != 1):
            raise FileObservationError("preview_source_mismatch")
        kinds = {"text", "number", "boolean"} if suffix == ".xlsx" else {"text"}
        if any(row["kind"] not in kinds or (row["location"] != location if location is not None
                                            else not DOCX_LOCATION.fullmatch(row["location"])) for row in rows):
            raise FileObservationError("preview_source_mismatch")
        return tuple(SourceValue(**row) for row in rows)

    return decode


def selected_pdf_raster(decode, selection, page):
    from jarvis.pdf_raster import PageRaster

    data = read_selected_bytes(selection, byte_budget=PDF_PNG_SOURCE_MAX_BYTES)
    width, height, png = decode(".pdf", data, {"raster_page": page}, None)
    if read_selected_bytes(selection, byte_budget=PDF_PNG_SOURCE_MAX_BYTES) != data:
        raise FileObservationError("selection_changed")
    return PageRaster(selection, digest(data), page, width, height, png)


def selected_image_pdf(decode, selection):
    from jarvis.image_pdf import ObservedImagePdf

    data = read_selected_bytes(selection, byte_budget=IMAGE_INPUT_MAX_BYTES)
    output = decode(selection.path.suffix.casefold(), data, {"image_pdf": True}, None)
    if read_selected_bytes(selection, byte_budget=IMAGE_INPUT_MAX_BYTES) != data:
        raise FileObservationError("selection_changed")
    return ObservedImagePdf(selection, output)

def fixture_preview(choose_target, decode, *, selected_decode=None):
    """Keep the selected read distinct from OCR, indexing and conversion."""
    read_selected = decode if selected_decode is None else selected_decode
    def bind_target(path):
        suffix = path.suffix.casefold()
        target = None if suffix == ".docx" else choose_target(path)
        coordinates, location = request_target(suffix, target)

        def bound_decode(actual_suffix, data):
            if actual_suffix != suffix:
                raise FileObservationError("sandbox_target_format_changed")
            return read_selected(actual_suffix, data, coordinates, location)

        return bound_decode

    def unbound(suffix, data):
        raise FileObservationError("sandbox_document_target_required")

    if decode is None:
        return SandboxFixturePreview(unbound, bind_target=bind_target)

    def search(selection, query, *, full=False, cancelled=None, progress=None, index_path=None):
        budget = PDF_FULL_OCR_INPUT_BUDGET if full else PDF_SEARCH_INPUT_BUDGET
        data = read_selected_bytes(selection, byte_budget=budget)
        if index_path is not None and full:
            return search_ocr_index(selection, query, data, index_path, cancelled, progress)
        if full:
            result = decode(".pdf", data, {"query": query, "full_ocr": True}, None,
                            cancelled=cancelled, progress=progress)
        else:
            result = decode(".pdf", data, {"query": query}, None)
        if read_selected_bytes(selection, byte_budget=budget) != data:
            raise FileObservationError("selection_changed")
        label = "Tarama durduruldu.\n" if full and result.unsearched_pages and cancelled and cancelled() else ""
        return label + render_pdf_search_result(result)

    def search_ocr_index(selection, query, data, index_path, cancelled, progress):
        from jarvis.document_index import DocumentFolderIndex
        from jarvis.file_changes import select_folder_preview
        from wasm_preview_session import PdfFixtureSearchResult
        import sqlite3

        name = selection.path.name
        folder = select_folder_preview(selection.path.parent)
        identity = digest(data)
        try:
            with DocumentFolderIndex(index_path, folder, ".pdf:ocr-pages") as index:
                key = ocr_search_key(query)
                page_key = lambda page: f"{page}:{name}"
                manifest = index.current(name, identity)
                pages = None
                if manifest and len(key) >= 3 and not (cancelled and cancelled()):
                    coverage = manifest[2]
                    candidates = range(1, coverage + 1)
                    if all(index.current(page_key(page), identity) for page in candidates):
                        index.visited.add(name)
                        pages = [page for page in candidates
                                 if index.misses(page_key(page), identity, (key,)) is None]
                if pages == []:
                    if read_selected_bytes(selection, byte_budget=PDF_FULL_OCR_INPUT_BUDGET) != data:
                        raise FileObservationError("selection_changed")
                    if progress:
                        progress(coverage, coverage)
                    return ("Yerel OCR indeksinde e\u015fle\u015fme yok; eski OCR tahmini, yeniden taranmad\u0131.\n"
                            + render_pdf_search_result(PdfFixtureSearchResult((), coverage, 0, False)))
                if pages and len(pages) < coverage:
                    result = decode(".pdf", data, {"query": query, "full_ocr": True, "ocr_pages": pages},
                                    None, cancelled=cancelled, progress=progress)
                    if read_selected_bytes(selection, byte_budget=PDF_FULL_OCR_INPUT_BUDGET) != data:
                        raise FileObservationError("selection_changed")
                    excluded = coverage - len(pages)
                    if (result.page_count != coverage or result.unsearched_pages < excluded
                            or any(not row.location.endswith(":ocr") or int(row.location.split(":")[1]) not in pages
                                   for row in result.matches)):
                        raise FileObservationError("ocr_index_coverage_changed")
                    pending = result.unsearched_pages - excluded
                    label = "Tarama durduruldu.\n" if pending and cancelled and cancelled() else ""
                    return (label + f"{excluded} sayfa yerel OCR indeksiyle elendi; {len(pages)} aday sayfa.\n"
                            + render_pdf_search_result(replace(result, page_count=len(pages), unsearched_pages=pending)))
                result, captured = decode(".pdf", data, {"query": query, "full_ocr": True, "full_index": True},
                                          None, cancelled=cancelled, progress=progress)
                if read_selected_bytes(selection, byte_budget=PDF_FULL_OCR_INPUT_BUDGET) != data:
                    raise FileObservationError("selection_changed")
                stopped = bool(cancelled and cancelled())
                try:
                    pages = checked_pdf_index_pages(captured)
                except FileObservationError:
                    pages = ()
                complete = not stopped and not result.unsearched_pages and len(pages) == result.page_count
                if complete:
                    index.remember(name, identity, (), coverage=len(pages))
                    for number, page in enumerate(pages, 1):
                        index.remember(page_key(number), identity, (ocr_search_key(page),))
                else:
                    index.forget(name)
                label = "Tarama durduruldu.\n" if stopped and result.unsearched_pages else ""
                label += "Yerel OCR indeksi haz\u0131r.\n" if complete else "Tam OCR indeksi olu\u015fturulmad\u0131.\n"
                return label + render_pdf_search_result(result)
        except sqlite3.Error as exc:
            raise FileObservationError("document_index_unavailable") from exc

    def folder_pdf_search(data, query):
        return decode(".pdf", data, {"query": query, "native_only": True}, None)

    def pdf_summary_ocr(data, query, cancelled, progress):
        _, pages = decode(".pdf", data, {"query": query, "full_ocr": True, "full_index": True}, None,
                          cancelled=cancelled, progress=progress)
        return pages

    def folder_pdf_index(data):
        return decode(".pdf", data, {"pdf_index": True}, None)

    def pdf_page_read(data, page):
        if len(data) > INPUT_LIMIT:
            return None
        try:
            coordinates, location = request_target(".pdf", page)
        except FileObservationError:
            return None
        rows = decode(".pdf", data, coordinates, location)
        if len(rows) != 1 or rows[0].location != location or rows[0].kind != "text":
            raise FileObservationError("sandbox_result_wrong_location")
        return rows[0].text

    def workbook_cells(data):
        return decode(".xlsx", data, {"workbook_cells": True}, None)

    def pdf_docx(data):
        return decode(".pdf", data, {"pdf_docx": True}, None)

    def pdf_table(data, page, table):
        return decode(".pdf", data, {"pdf_table": [page, table]}, None)

    def office_converter(suffix):
        return lambda data: decode(suffix, data, {"office_pdf": True}, None)

    return SandboxFixturePreview(unbound, pdf_search=search, bind_target=bind_target,
                                 pdf_full_search=lambda selected, query, stop, progress, **options: search(
                                     selected, query, full=True, cancelled=stop, progress=progress, **options),
                                 pdf_folder_search=folder_pdf_search, pdf_folder_index=folder_pdf_index,
                                 pdf_summary_ocr=pdf_summary_ocr, pdf_page_read=pdf_page_read, workbook_cells=workbook_cells,
                                 pdf_raster=partial(selected_pdf_raster, decode), image_pdf=partial(selected_image_pdf, decode),
                                 pdf_docx=pdf_docx, pdf_table=pdf_table,
                                 office_pdf={suffix: office_converter(suffix) for suffix in OFFICE_PDF_SUFFIXES})


def _workbook_cells(lab, data):
    """Only the offline guest calls the resource-bound workbook codec."""
    from probe_codec import probe
    from probe_staging import staging_directory
    from jarvis.structured_documents import StructuredLimits

    profile = "Jarvis.Readers.Fixture"
    approved = lab / "approved"
    with staging_directory(profile, approved) as work:
        path = work / "selected.xlsx"
        with path.open("xb") as stream:
            stream.write(data)
        result = probe(path, limits=StructuredLimits(4_000_000, 512, 8192, 65536, 8),
                       input_budget=INPUT_LIMIT, output_budget=OUTPUT_LIMIT,
                       memory_bytes=512 * 1024 * 1024, timeout_ms=5000,
                       appcontainer_profile=profile, approved_root=approved)
    if result["source_sha256"] != digest(data):
        raise FileObservationError("sandbox_source_mismatch")
    return result["values"], ["workbook_cells"]


def _selected_workbook_cell(rows, selector):
    area, sheet = selector.get("range"), selector.get("sheet")
    if (set(selector) != {"sheet", "range"} or not isinstance(sheet, str)
            or not 1 <= len(sheet) <= 31 or not sheet.isprintable()
            or not isinstance(area, (list, tuple)) or len(area) != 4
            or any(type(n) is not int for n in area)
            or area[:2] != area[2:] or not 1 <= area[0] <= 1048576 or not 1 <= area[1] <= 16384):
        raise FileObservationError("sandbox_document_target_required")
    cell = f"{_column_label(area[1])}{area[0]}"
    reference = f"{sheet}:{cell}"
    matches = []
    for row in rows:
        prefix, _, address = row["location"].partition(":")
        number, _, address = address.partition(":")
        suffix = ":formula" if row["kind"] == "formula" else ""
        if prefix == "sheet" and number.isdecimal() and address == reference + suffix:
            text = row["text"] if not suffix else f"{row['text']} (formül, hesaplanmadı)"
            matches.append({"location": f"{sheet}!{cell}", "text": text, "kind": row["kind"]})
    if len(matches) != 1:
        raise FileObservationError("workbook_cell_unavailable")
    return matches


def guest(nonce):
    from wasm_preview_session import pdf_search_rows, render_pdf_fixture, synthetic_preview

    if not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise ValueError("invalid_sandbox_nonce")
    inbox, outbox, lab = map(Path, (INPUT, RECEIPT, LAB))
    # A writable input mapping would violate the lab contract even though
    # only a synthetic scratch folder is ever mapped.
    sentinel = inbox / (nonce + ".readonly-test")
    try:
        with sentinel.open("xb"):
            pass
    except PermissionError:
        pass
    else:
        sentinel.unlink()
        raise ValueError("sandbox_input_not_readonly")
    with (inbox / (nonce + ".json")).open("rb") as f:
        meta = json.loads(f.read(4097))
    selector = {name: value for name, value in meta.items() if name not in ("suffix", "sha256")}
    budget = fixture_input_budget(meta["suffix"], selector)
    with (inbox / (nonce + ".bin")).open("rb") as f:
        data = f.read(budget + 1)
    if not 1 <= len(data) <= budget or digest(data) != meta["sha256"]:
        raise ValueError("sandbox_source_mismatch")
    node = lab / "bin" / "node.exe"
    # Only privately pinned developer bundles containing the ready reader opt in.
    use_ready_tools = (lab / "scripts" / "document_preparation" / "docling_site").is_dir()
    use_openpyxl = use_ready_tools and meta["suffix"] == ".xlsx" and set(selector) == {"sheet", "range"}
    if not use_openpyxl and digest(node.read_bytes()) != NODE_SHA:
        raise ValueError("sandbox_node_changed")
    if use_openpyxl:
        values, _ = _workbook_cells(lab, data)
        rows, flags = _selected_workbook_cell(values, selector), []
    elif selector.get("pdf_index") is True:
        from wasm_preview_session import pdf_index_rows
        rows, flags = pdf_index_rows(node, lab / "assets", data,
                                     appcontainer_profile="Jarvis.Readers.Fixture", approved_root=lab / "approved")
    elif isinstance(selector.get("query"), list):
        from wasm_preview_session import pdf_search_alternatives_rows
        rows, flags = pdf_search_alternatives_rows(
            node, lab / "assets", data, selector["query"],
            appcontainer_profile="Jarvis.Readers.Fixture", approved_root=lab / "approved")
    elif "query" in selector:
        rows, flags = pdf_search_rows(node, lab / "assets", data, selector["query"],
                                      full=selector.get("full_ocr") is True,
                                      appcontainer_profile="Jarvis.Readers.Fixture",
                                      approved_root=lab / "approved")
        if selector.get("native_only") is not True and (lab / "assets" / "ocr-fixture-manifest.json").is_file():
            from pdf_fixture_search_ocr import complete_pdf_ocr
            if selector.get("full_ocr") is True:
                deadline = monotonic() + FULL_OCR_SECONDS
                stop = inbox / (nonce + ".stop")
                progress_file = outbox / (nonce + ".progress")
                progress_tmp = outbox / (nonce + ".progress.tmp")

                def save_progress(done, total):
                    # A transient sharing violation may hide one update, not a search result.
                    try:
                        progress_tmp.write_bytes(f"{done}/{total}".encode("ascii"))
                        progress_tmp.replace(progress_file)
                    except OSError:
                        pass

                capture = [] if selector.get("full_index") is True else None
                rows, flags = complete_pdf_ocr(
                    lab, data, selector["query"], rows, flags, full=True,
                    cancelled=lambda: stop.exists() or monotonic() >= deadline,
                    progress=save_progress, index_pages=capture,
                    only_pages=tuple(selector["ocr_pages"]) if "ocr_pages" in selector else None)
                if capture:
                    try:
                        payload = encode_response(digest(data),
                            [{"location": f"page:{i}", "kind": "text", "text": page}
                             for i, page in enumerate(capture, 1)],
                            [PROOF, nonce, "pdf_index_complete", f"pages:{len(capture)}"],
                            output_budget=PDF_INDEX_RECEIPT_BYTES)
                    except ProbeProtocolError:
                        pass
                    else:
                        with (outbox / (nonce + ".index")).open("xb") as stream:
                            stream.write(payload)
            else:
                rows, flags = complete_pdf_ocr(lab, data, selector["query"], rows, flags)
    elif "image_pdf" in selector:
        from image_pdf_component import convert_image_pdf

        art = convert_image_pdf(lab, data, meta["suffix"])
        if art.source_digest != meta["sha256"]:
            raise FileObservationError("sandbox_source_mismatch")
        details = {"width": art.width, "height": art.height, "pdf_sha256": digest(art.pdf)}
        rows, flags = [{"location":"image:1", "text":json.dumps(details), "kind":"text"}], ["image_pdf"]
        with (outbox / (nonce + ".pdf")).open("xb") as output:
            output.write(art.pdf)
    elif "office_pdf" in selector:
        from office_pdf_component import render_office

        payload = render_office(lab, meta["suffix"], data)
        with (outbox / (nonce + ".office")).open("xb") as output:
            output.write(payload)
        rows, flags = [{"location": meta["suffix"], "text": digest(payload), "kind": "text"}], ["office_pdf"]
    elif "pdf_docx" in selector or "pdf_table" in selector:
        from pdf_editable_docx_codec import convert_pdf_export

        table = selector.get("pdf_table")
        payload = convert_pdf_export(lab, data, table=table)
        with (outbox / (nonce + ".office")).open("xb") as output:
            output.write(payload)
        location = f"page:{table[0]}:table:{table[1]}" if table else "document"
        rows, flags = [{"location": location, "text": digest(payload), "kind": "text"}], list(selector)
    elif "raster_page" in selector:
        from probe_staging import staging_directory

        profile, approved = "Jarvis.Readers.Fixture", lab / "approved"
        page = selector["raster_page"]
        with staging_directory(profile, approved) as work:
            path = work / "selected.pdf"
            with path.open("xb") as stream:
                stream.write(data)
            raster = render_pdf_fixture(lab, observe_read_candidate(path), page)
        if raster.source_digest != digest(data) or raster.page != page:
            raise FileObservationError("sandbox_source_mismatch")
        row = {"schema": 1, "source_sha256": raster.source_digest, "page": page,
               "width": raster.width, "height": raster.height, "raster_sha256": raster.digest}
        rows, flags = [{"location": f"page:{page}", "text": json.dumps(row), "kind": "text"}], ["pdf_raster"]
        with (outbox / (nonce + ".png")).open("xb") as image:
            image.write(raster.png)
    elif "workbook_cells" in selector:
        rows, flags = _workbook_cells(lab, data)
    else:
        reader = synthetic_preview(node, lab / "assets", pdf_page=meta["page"] if meta["suffix"] == ".pdf" else 1,
                                   xlsx_sheet=meta["sheet"] if meta["suffix"] == ".xlsx" else "Sheet1",
                                   xlsx_range=tuple(meta["range"]) if meta["suffix"] == ".xlsx" else (1, 1, 1, 1),
                                   include_docx=True, appcontainer_profile="Jarvis.Readers.Fixture",
                                   approved_root=lab / "approved")
        values = reader.decode(meta["suffix"], data)
        rows, flags = [asdict(v) for v in values], []
    payload = encode_response(digest(data), rows, [PROOF, nonce, *flags],
                              output_budget=PDF_INDEX_RECEIPT_BYTES if selector.get("pdf_index") is True else OUTPUT_LIMIT)
    with (outbox / (nonce + ".json")).open("xb") as f:
        f.write(payload)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--guest":
        raise SystemExit(2)
    guest(sys.argv[2])
