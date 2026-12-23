"""15.2 CSV -> XLSX candidate, preserving textual cell values, not type inference.

A leading '=' or an Excel error string remains text. No formula execution,
links, inferred numbers or claims about original visual layout.
"""
import csv
from dataclasses import dataclass
from io import BytesIO, StringIO
from re import fullmatch
from unicodedata import category, normalize

from jarvis.documents.document_analysis import _csv_records, _xlsx_records
from .file_documents import DocumentRead
from .file_identity import FileObservationError
from .file_changes import prepare_create
from jarvis.documents.structured_documents import StructuredLimits, _office_preflight


@dataclass(frozen=True, slots=True)
class WorkbookExport:
    data: bytes
    source_digest: str
    limitations: tuple[str, ...]


def _grid(document, limits):
    try:
        rows = _csv_records(document)
    except ValueError as exc:
        raise FileObservationError("invalid_csv_coordinates") from exc
    if not rows:
        raise FileObservationError("empty_csv")
    width = max(max(cells) for cells in rows.values())
    height = max(rows)
    if (height > 1048576 or width > 16384 or height * width > limits.values
            or sum(len(v.text) for cells in rows.values() for v in cells.values()) > limits.characters):
        raise FileObservationError("workbook_cell_budget_exceeded")
    if set(rows) != set(range(1, height + 1)):
        raise FileObservationError("missing_csv_record")
    for cells in rows.values():
        if set(cells) != set(range(1, len(cells) + 1)):
            raise FileObservationError("missing_csv_cell")
        for value in cells.values():
            if (len(value.text.encode("utf-16-le")) // 2 > 32767
                    or any((ord(c) < 32 and c not in "\t\n\r") or ord(c) in (0xFFFE, 0xFFFF)
                           for c in value.text)):
                raise FileObservationError("unrepresentable_workbook_text")
    return rows, width, height


def _workbook_codec():
    from openpyxl import Workbook, load_workbook
    from openpyxl.xml import DEFUSEDXML

    return Workbook, load_workbook, DEFUSEDXML


def csv_workbook_available():
    try:
        return bool(_workbook_codec()[2])
    except ImportError:
        return False


def prepare_csv_workbook(document, folder, name, *, output_budget, limits):
    if (not isinstance(document, DocumentRead) or not isinstance(limits, StructuredLimits)
            or not isinstance(name, str) or not name.casefold().endswith(".xlsx")
            or type(output_budget) is not int or output_budget <= 0):
        raise FileObservationError("invalid_workbook_export")
    rows, width, height = _grid(document, limits)
    try:
        Workbook, load_workbook, DEFUSEDXML = _workbook_codec()
    except ImportError as exc:
        raise FileObservationError("candidate_engine_unavailable") from exc
    if not DEFUSEDXML:
        raise FileObservationError("safe_xml_engine_required")
    try:
        book = Workbook()
        try:
            table = book.active
            table.title = "CSV"
            for row, cells in rows.items():
                for col, value in cells.items():
                    cell = table.cell(row, col, value.text)
                    cell.data_type = "s"
            output = BytesIO()
            book.save(output)
            data = output.getvalue()
        finally:
            book.close()
        if len(data) > output_budget:
            raise FileObservationError("budget_exceeded")
        _office_preflight(data, limits)
        reopened = load_workbook(BytesIO(data), read_only=False, data_only=False, keep_links=False)
        try:
            if reopened.sheetnames != ["CSV"]:
                raise FileObservationError("workbook_reopen_mismatch")
            table = reopened["CSV"]
            if (table.max_row, table.max_column) != (height, width):
                raise FileObservationError("workbook_reopen_mismatch")
            for row in range(1, height + 1):
                for col in range(1, width + 1):
                    cell = table.cell(row, col)
                    expected = rows[row].get(col)
                    # Excel represents empty strings as empty inline strings.
                    if expected is None or expected.text == "":
                        if cell.value not in (None, "") or cell.data_type == "f":
                            raise FileObservationError("workbook_reopen_mismatch")
                    elif cell.value != expected.text or cell.data_type != "s":
                        raise FileObservationError("workbook_reopen_mismatch")
        finally:
            reopened.close()
    except FileObservationError:
        raise
    except Exception as exc:
        raise FileObservationError("workbook_export_failed") from exc
    artifact = WorkbookExport(data, document.digest, (*document.limitations,
        "csv_values_preserved_as_text_not_inferred_types",
        "empty_and_missing_cells_not_distinguished_in_excel",
        "source_layout_not_applicable"))
    return prepare_create(folder, name, data, byte_budget=output_budget), artifact


def prepare_workbook_csv(document, folder, name, *, sheet, output_budget, limits):
    """Developer candidate: export one already observed sheet as plain CSV.

    This does not open a workbook, select a sheet, write a file, or enable
    any reader. CSV has no cell types and is not a layout-preserving format.
    """
    if (not isinstance(document, DocumentRead) or not isinstance(limits, StructuredLimits)
            or not isinstance(name, str) or not name.casefold().endswith(".csv")
            or not isinstance(sheet, str) or not sheet or ":" in sheet
            or type(output_budget) is not int or output_budget <= 0):
        raise FileObservationError("invalid_workbook_export")
    try:
        rows = _xlsx_records(document, sheet)
    except ValueError as exc:
        raise FileObservationError(str(exc)) from exc
    height, width = max(rows), max(max(cells) for cells in rows.values())
    if (height * width > limits.values
            or sum(len(v.text) for cells in rows.values() for v in cells.values()) > limits.characters):
        raise FileObservationError("workbook_cell_budget_exceeded")

    def text(cell):
        if cell is None:
            return ""
        raw = cell.text
        normalized = normalize("NFKC", raw).lstrip()
        if (cell.kind not in ("text", "number", "date", "boolean")
                or any((category(ch) in ("Cc", "Cf") and ch not in "\t\r\n") for ch in raw)
                or raw.startswith(("\t", "\r", "\n"))
                or (normalized.startswith(("=", "+", "-", "@"))
                    and not (cell.kind == "number" and fullmatch(
                        r"-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", raw)))):
            raise FileObservationError("unsafe_csv_cell")
        return raw

    expected = [[text(rows.get(row, {}).get(col)) for col in range(1, width + 1)]
                for row in range(1, height + 1)]
    buffer = StringIO(newline="")
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL)
    data = bytearray()
    for row in expected:
        writer.writerow(row)
        encoded = buffer.getvalue().encode("utf-8")
        if len(data) + len(encoded) > output_budget:
            raise FileObservationError("budget_exceeded")
        data.extend(encoded)
        buffer.seek(0)
        buffer.truncate()
    result = bytes(data)
    if list(csv.reader(StringIO(result.decode("utf-8"), newline=""), strict=True)) != expected:
        raise FileObservationError("csv_reopen_mismatch")
    artifact = WorkbookExport(result, document.digest, (*document.limitations,
        "selected_sheet_only", "csv_does_not_preserve_workbook_layout_or_types",
        "blank_and_missing_cells_not_distinguished_in_csv"))
    return prepare_create(folder, name, result, byte_budget=output_budget), artifact
