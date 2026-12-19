"""Opt-in Windows synthetic-document preview through the existing Jarvis session."""

from hashlib import sha256
from pathlib import Path
import re

from codec_protocol import ProbeProtocolError, decode_response, digest
from prepare_wasm_readers import ASSETS
from probe_staging import approved_directory, staging_directory
from windows_job_probe import JobFailure, run_job

from jarvis.file_documents import FileObservationError, LocalStructuredPreview, SourceValue, read_selected_bytes
from jarvis.structured_documents import StructuredLimits, _office_preflight
from jarvis.windows_file_effects import observe_read_candidate


HERE = Path(__file__).resolve().parent
INPUT_BUDGET = 64 * 1024
OUTPUT_BUDGET = 16 * 1024
# Diagnostic binary only: docx-wasm 0.4.23-rc1, never downloaded by this adapter.
DOCX_WASM_SHA256 = "9eef2299f8b8e20d3e0b3e3287ff3bbeaedc818cd19eb04a138af5e748201f38"
DOCX_LOCATION = re.compile(r"body:block:[1-9][0-9]{0,5}:(?:paragraph|row:[1-9][0-9]{0,5}:column:[1-9][0-9]{0,5})")


class _WordFixturePreview(LocalStructuredPreview):
    def supports(self, path):
        return super().supports(path) or Path(path).suffix.casefold() == ".docx"


def _column_label(n):
    result = ""
    while n:
        n, remainder = divmod(n - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _verified_module(root, kind):
    selection = observe_read_candidate(root / (kind + ".wasm"))
    module = read_selected_bytes(selection, byte_budget=8 * 1024 * 1024)
    expected = DOCX_WASM_SHA256 if kind == "docx" else ASSETS[kind].wasm_sha256
    if sha256(module).hexdigest() != expected:
        raise FileObservationError("unverified_preview_module")
    return module


def synthetic_preview(node, assets, *, pdf_page, xlsx_sheet, xlsx_range, include_docx=False, pdf_ocr=None):
    """Build a reader for generated fixtures, never load it at normal startup."""
    node = Path(node)
    if not node.is_absolute() or node.name.casefold() != "node.exe" or not node.is_file():
        raise ValueError("explicit_local_node_required")
    assets = approved_directory(assets)
    if type(include_docx) is not bool:
        raise ValueError("explicit_docx_fixture_flag_required")
    if pdf_ocr is not None and not callable(pdf_ocr):
        raise ValueError("explicit_pdf_ocr_reader_required")
    if type(pdf_page) is not int or not 1 <= pdf_page <= 100:
        raise ValueError("explicit_pdf_page_required")
    if (not isinstance(xlsx_sheet, str) or not 1 <= len(xlsx_sheet) <= 31 or not xlsx_sheet.isprintable()
            or type(xlsx_range) is not tuple or len(xlsx_range) != 4
            or any(type(n) is not int for n in xlsx_range)):
        raise ValueError("explicit_xlsx_range_required")
    r1, c1, r2, c2 = xlsx_range
    if (not 1 <= r1 <= r2 <= 1048576 or not 1 <= c1 <= c2 <= 16384
            or (r2 - r1 + 1) * (c2 - c1 + 1) > 32):
        raise ValueError("explicit_xlsx_range_required")
    locations = {f"{xlsx_sheet}!{_column_label(c)}{r}"
                 for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)}

    def decode(suffix, data):
        if type(data) is not bytes or not 1 <= len(data) <= INPUT_BUDGET:
            raise FileObservationError("invalid_preview_input")
        if suffix == ".pdf":
            kind, selector, allowed = "pdf", (str(pdf_page),), {f"page:{pdf_page}"}
        elif suffix == ".xlsx":
            kind, selector, allowed = "xlsx", (xlsx_sheet, *map(str, xlsx_range)), locations
        elif suffix == ".docx" and include_docx:
            _office_preflight(data, StructuredLimits(4_000_000, 256, 32, 8192, 10))
            kind, selector, allowed = "docx", (), None
        else:
            raise FileObservationError("unsupported_preview_format")
        try:
            module = _verified_module(assets, kind)
            with staging_directory() as root:
                (root / "input.bin").write_bytes(data)
                (root / (kind + ".wasm")).write_bytes(module)
                readable = (HERE / "wasm_preview_child.cjs", HERE / "probe_pdfium_wasm.cjs",
                            HERE / "probe_xlsx_wasm.cjs", root / "input.bin", root / (kind + ".wasm"))
                if kind == "docx":
                    readable += (HERE / "probe_docx_wasm.cjs",)
                args = ("--permission", *(f"--allow-fs-read={path}" for path in readable),
                        f"--allow-fs-write={root / 'preview.json'}", str(readable[0]), kind, *selector)
                if run_job(node, args, cwd=root,
                           memory_bytes=192 * 1024 * 1024, timeout_ms=3000, fresh_environment=True) != 0:
                    raise FileObservationError("preview_child_failed")
                output = observe_read_candidate(root / "preview.json")
                receipt = read_selected_bytes(output, byte_budget=OUTPUT_BUDGET)
                rows, limitations = decode_response(receipt, source_digest=digest(data),
                                          output_budget=OUTPUT_BUDGET, value_budget=32, character_budget=8192)
                if kind == "docx":
                    valid = all(row["kind"] == "text" and DOCX_LOCATION.fullmatch(row["location"]) for row in rows)
                else:
                    valid = all(row["location"] in allowed for row in rows)
                if not valid:
                    raise FileObservationError("preview_source_mismatch")
                if kind == "pdf" and limitations == ["pdf_selected_page_no_text"]:
                    if rows != [{"location": f"page:{pdf_page}", "text": "", "kind": "text"}]:
                        raise FileObservationError("preview_source_mismatch")
                    if pdf_ocr is None:
                        raise FileObservationError("pdf_preview_text_unavailable")
                    result = pdf_ocr(data, pdf_page)
                    if (type(result) is not tuple or not result or any(
                            type(row) is not SourceValue or not row.location.startswith(f"page:{pdf_page}:ocr:")
                            for row in result)):
                        raise FileObservationError("preview_source_mismatch")
                    return result
                return tuple(SourceValue(**row) for row in rows)
        except (OSError, ProbeProtocolError, JobFailure) as error:
            raise FileObservationError("preview_child_failed") from error

    return (_WordFixturePreview if include_docx else LocalStructuredPreview)(decode)
