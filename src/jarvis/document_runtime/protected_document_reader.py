"""Protected selected-document readers and converters."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
import json
from pathlib import Path
import re
from typing import Callable

from jarvis.document_runtime.codec_protocol import ProbeProtocolError, decode_response, digest
from jarvis.document_runtime.wasm_preview_session import PDF_SEARCH_PAGE_LIMIT
from jarvis.document_conversion import EXPORT_MAX_BYTES, PDF_PNG_SOURCE_MAX_BYTES, PdfEditableDocx, PdfTableWorkbook
from jarvis.file_documents import DocumentIsolationUnavailable, LocalStructuredPreview, SourceValue, read_selected_bytes
from jarvis.file_identity import FileObservationError
from jarvis.documents.image_pdf import IMAGE_INPUT_MAX_BYTES, IMAGE_SUFFIXES
from jarvis.windows_file_handles import observe_read_candidate

INPUT_LIMIT = 64 * 1024
OUTPUT_LIMIT = 16 * 1024
FORMATS = (".pdf", ".docx", ".xlsx")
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
class SelectedDocumentPreview(LocalStructuredPreview):
    bind_target: Callable | None = None
    pdf_raster: Callable | None = None
    image_pdf: Callable | None = None

    def supports(self, path):
        return Path(path).suffix.casefold() in FORMATS

    def select(self, path):
        selected = super(SelectedDocumentPreview, self).select(path)
        if self.bind_target is None:
            return selected
        decode = self.bind_target(selected.source.path)
        return replace(selected, reader=replace(self, decode=decode, bind_target=None))


@contextmanager
def isolated_selected_reader(guest, *, xlsx_module=None):
    from jarvis.document_runtime.isolated_workspace import temporary_reader_scope
    from jarvis.document_runtime.wasm_preview_session import stage_selected_preview_runtime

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
sys.path.insert(0, str(source / "src"))
from jarvis.document_runtime.pdf_editable_docx_codec import _write_workbook

with open("table.json", encoding="utf-8") as stream:
    grid, page, table = json.load(stream)
with open("result.xlsx", "xb") as stream:
    stream.write(_write_workbook(grid, page, table))
"""


def _stage_verified_workbook_runtime(guest, expected_digest, target):
    from jarvis.document_runtime.package_verification import _stage_verified_package

    snapshot = target / "verified"
    _stage_verified_package(guest, snapshot, expected_digest)
    return snapshot


def isolated_workbook_cells(guest, expected_digest, data):
    from jarvis.document_runtime.isolated_workspace import temporary_reader_scope
    from jarvis.document_runtime.windows_job import JobFailure, run_job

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
            script = runtime / "verified/source/src/jarvis/document_runtime/workbook_worker.py"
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
    from jarvis.document_runtime.pdf_editable_docx_codec import _checked_pages, _table_grid
    from jarvis.document_runtime.isolated_workspace import staging_directory, temporary_reader_scope
    from jarvis.document_runtime.wasm_preview_session import stage_selected_preview_runtime, verified_pdf_geometry
    from jarvis.document_runtime.windows_job import JobFailure, run_job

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
                args = ("-I", "-B", "-c", _WRITE_PDF_TABLE, str(runtime / "verified/source"))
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
    from jarvis.document_runtime.wasm_preview_session import (DOCX_LOCATION, _preview_rows, parse_pdf_alternatives_result,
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
            from jarvis.document_runtime.image_pdf_component import convert_verified_image
            from jarvis.document_runtime.windows_job import JobFailure

            if (set(coordinates) != {"image_pdf"} or coordinates["image_pdf"] is not True
                    or location is not None or guest_assets is None):
                raise FileObservationError("invalid_image_pdf_request")
            try:
                return convert_verified_image(node, assets, guest_assets / "jimp-browser.mjs", data, suffix,
                                              profile=profile, approved=staging)
            except (OSError, ValueError, JobFailure, ProbeProtocolError) as exc:
                raise FileObservationError("image_pdf_conversion_failed") from exc
        if suffix == ".pdf" and "pdf_docx" in coordinates:
            from jarvis.document_runtime.pdf_editable_docx_codec import convert_verified_pdf_docx
            from jarvis.document_runtime.windows_job import JobFailure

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
    from jarvis.documents.pdf_raster import PageRaster

    data = read_selected_bytes(selection, byte_budget=PDF_PNG_SOURCE_MAX_BYTES)
    width, height, png = decode(".pdf", data, {"raster_page": page}, None)
    if read_selected_bytes(selection, byte_budget=PDF_PNG_SOURCE_MAX_BYTES) != data:
        raise FileObservationError("selection_changed")
    return PageRaster(selection, digest(data), page, width, height, png)


def selected_image_pdf(decode, selection):
    from jarvis.documents.image_pdf import ObservedImagePdf

    data = read_selected_bytes(selection, byte_budget=IMAGE_INPUT_MAX_BYTES)
    output = decode(selection.path.suffix.casefold(), data, {"image_pdf": True}, None)
    if read_selected_bytes(selection, byte_budget=IMAGE_INPUT_MAX_BYTES) != data:
        raise FileObservationError("selection_changed")
    return ObservedImagePdf(selection, output)

def fixture_preview(choose_target, read_selected):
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

    return SelectedDocumentPreview(unbound, bind_target=bind_target)
