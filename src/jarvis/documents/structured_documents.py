"""15.2 candidate document codecs, explicitly enabled in isolated preparation.

Not a production sandbox. Office container preflight and output limits are not
a bound on parser CPU/RAM. Actual Windows worker isolation remains mandatory.
No auto-install, external fetch, macro execution, formula evaluation or OCR.
"""
import csv
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO, StringIO
from zipfile import ZipFile, BadZipFile

from jarvis.file_documents import (DocumentRead, ReadFailure,
                             SourceValue, read_selected_bytes)
from jarvis.file_identity import FileObservationError, SelectedFile


@dataclass(frozen=True, slots=True)
class StructuredLimits:
    expanded_bytes: int
    entries: int
    values: int
    characters: int
    pages: int

    def __post_init__(self):
        if any(type(x) is not int or x <= 0 for x in (
                self.expanded_bytes, self.entries, self.values, self.characters, self.pages)):
            raise ValueError("invalid_structured_limits")


def _office_preflight(raw, limits):
    try:
        with ZipFile(BytesIO(raw)) as archive:
            members = archive.infolist()
            names = [m.filename.casefold() for m in members]
            if len(members) > limits.entries or sum(m.file_size for m in members) > limits.expanded_bytes:
                raise FileObservationError("expanded_budget_exceeded")
            if len(set(names)) != len(names) or any(m.flag_bits & 1 for m in members):
                raise FileObservationError("ambiguous_or_encrypted_package")
            if any(name.endswith("vbaproject.bin") or name.startswith(("xl/externallinks/", "word/embeddings/"))
                   for name in names):
                raise FileObservationError("active_or_embedded_package")
            # Never extract to disk. Reject DTD/entity declarations including
            # UTF-16/32 forms before handing XML to candidate parsers.
            for member in members:
                if member.filename.casefold().endswith((".xml", ".rels")):
                    data = archive.read(member).replace(b"\x00", b"").upper()
                    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
                        raise FileObservationError("unsafe_xml")
    except (BadZipFile, OSError, RuntimeError, NotImplementedError) as exc:
        raise FileObservationError("invalid_office_package") from exc


def _worksheet_bounds(archive, path, remaining):
    """Bound sparse expansion before openpyxl materializes any row.

    Read the actual worksheet part chosen by the candidate reader, not its
    untrusted dimension hint. This candidate requires explicit coordinates.
    """
    from defusedxml.ElementTree import iterparse
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    highest_row = highest_col = row_number = previous_col = 0
    with archive.open(path) as stream:
        for event, node in iterparse(stream, events=("start", "end")):
            if event == "end":
                node.clear()
                continue
            if node.tag == ns + "row":
                label = node.get("r", "")
                if not label.isascii() or not label.isdecimal() or len(label) > 7:
                    raise FileObservationError("invalid_xlsx_coordinates")
                row_number = int(label)
                if not highest_row < row_number <= 1048576:
                    raise FileObservationError("invalid_xlsx_coordinates")
                highest_row, previous_col = row_number, 0
            elif node.tag == ns + "c":
                label = node.get("r", "")
                split = 0
                while split < len(label) and "A" <= label[split] <= "Z":
                    split += 1
                digits = label[split:]
                if (not 1 <= split <= 3 or not digits.isascii() or not digits.isdecimal()
                        or len(digits) > 7 or int(digits) != row_number or row_number == 0):
                    raise FileObservationError("invalid_xlsx_coordinates")
                column = 0
                for letter in label[:split]:
                    column = column * 26 + ord(letter) - ord("A") + 1
                if not previous_col < column <= 16384:
                    raise FileObservationError("invalid_xlsx_coordinates")
                previous_col = column
                highest_col = max(highest_col, column)
            if highest_row * max(1, highest_col) > remaining:
                raise FileObservationError("cell_budget_exceeded")
    return highest_row, highest_col


def decode_structured(raw, suffix, limits):
    if not isinstance(limits, StructuredLimits):
        raise FileObservationError("structured_limits_required")
    values, limitations = [], []
    chars = 0

    def emit(location, text, kind="text"):
        nonlocal chars
        chars += len(text)
        if len(values) >= limits.values or chars > limits.characters:
            raise FileObservationError("output_budget_exceeded")
        values.append(SourceValue(location, text, kind))

    try:
        if suffix == ".xlsx":
            _office_preflight(raw, limits)
            from openpyxl import load_workbook
            from openpyxl.xml import DEFUSEDXML
            if not DEFUSEDXML:
                raise FileObservationError("safe_xml_engine_required")
            book = load_workbook(BytesIO(raw), read_only=True, data_only=False, keep_links=False)
            try:
                remaining = limits.values
                with ZipFile(BytesIO(raw)) as archive:
                    bounds = []
                    for sheet in book.worksheets:
                        height, width = _worksheet_bounds(archive, sheet._worksheet_path, remaining)
                        remaining -= height * max(1, width)
                        bounds.append((height, width))
                for sheet_no, (sheet, (height, width)) in enumerate(zip(book.worksheets, bounds), 1):
                    if not height or not width:
                        continue
                    # Explicit checked bounds also prevent a lying dimension
                    # from omitting observed cells or generating huge gaps.
                    for row in sheet.iter_rows(min_row=1, max_row=height, min_col=1, max_col=width):
                        for cell in row:
                            if cell.value is None:
                                continue
                            location = f"sheet:{sheet_no}:{sheet.title}:{cell.coordinate}"
                            if cell.data_type == "f":
                                if not isinstance(cell.value, str):
                                    limitations.append(location + ":unsupported_formula")
                                    emit(location + ":formula", "unsupported formula", "formula")
                                    continue
                                location += ":formula"
                            if cell.data_type == "e":
                                limitations.append(location + ":cell_error")
                            kind = {"n": "number", "f": "formula", "e": "error",
                                    "b": "boolean", "d": "date"}.get(cell.data_type, "text")
                            emit(location, str(cell.value), kind)
            finally:
                book.close()
            limitations.append("xlsx_formulas_not_calculated_formats_not_verified")
        else:
            raise FileObservationError("unsupported_format")
    except ImportError as exc:
        raise FileObservationError("candidate_engine_unavailable") from exc
    except FileObservationError:
        raise
    except Exception as exc:
        raise FileObservationError("structured_read_failed") from exc
    if not values:
        raise FileObservationError("no_extracted_values")
    return tuple(values), tuple(limitations)


def _read_csv_rows(text):
    def records(delimiter):
        return list(csv.reader(StringIO(text, newline=""), delimiter=delimiter, strict=True))

    if ";" not in text:
        return records(",")

    try:
        comma = records(",")
    except csv.Error:
        comma = None
    try:
        semicolon = records(";")
    except csv.Error:
        semicolon = None

    semi_nonempty = [row for row in (semicolon or ()) if row]
    if semi_nonempty and len(semi_nonempty[0]) > 1:
        width = len(semi_nonempty[0])
        comma_nonempty = [row for row in (comma or ()) if row]
        comma_header = comma_nonempty[0] if comma_nonempty else ()
        if len(semi_nonempty) > 1 and all(len(row) == width for row in semi_nonempty):
            if len(comma_header) > 1:
                raise FileObservationError("ambiguous_csv_delimiter")
            return semicolon
        if len(comma_header) < 2 or any(len(row) != len(comma_header) for row in comma_nonempty):
            raise FileObservationError("ambiguous_csv_delimiter")

    if comma is None:
        raise FileObservationError("unreadable_text")
    return comma


def read_document(selection, *, byte_budget, structured_limits=None):
    """Read exactly the selected version within a caller-supplied byte budget."""
    if not isinstance(selection, SelectedFile):
        raise FileObservationError("selection_required")
    if type(byte_budget) is not int or byte_budget < 0:
        raise FileObservationError("invalid_budget")
    if selection.size > byte_budget:
        raise FileObservationError("budget_exceeded")
    suffix = selection.path.suffix.casefold()
    structured = suffix == ".xlsx" and structured_limits is not None
    if suffix not in (".txt", ".csv", ".md") and not structured:
        raise FileObservationError("unsupported_format")
    raw = read_selected_bytes(selection, byte_budget=byte_budget)
    if structured:
        values, limitations = decode_structured(raw, suffix, structured_limits)
        return DocumentRead(selection, sha256(raw).hexdigest(), values, limitations)
    try:
        text = raw.decode("utf-8-sig", errors="strict")
        if suffix == ".csv":
            rows = _read_csv_rows(text)
            values = tuple(SourceValue(f"record:{row_no}:column:{col_no}", value)
                           for row_no, row in enumerate(rows, 1)
                           for col_no, value in enumerate(row or [""], 1))
        else:
            values = tuple(SourceValue(f"line:{number}", line)
                           for number, line in enumerate(text.splitlines(), 1))
    except (UnicodeError, csv.Error) as exc:
        raise FileObservationError("unreadable_text") from exc
    return DocumentRead(selection, sha256(raw).hexdigest(), values)


def read_documents(selections, *, byte_budget, structured_limits=None):
    """Keep source identities and per-file failures; no writes or silent skips."""
    if type(byte_budget) is not int or byte_budget < 0:
        raise FileObservationError("invalid_budget")
    remaining = byte_budget
    results = []
    for selection in selections:
        if not isinstance(selection, SelectedFile):
            raise FileObservationError("selection_required")
        if selection.size > remaining:
            results.append(ReadFailure(selection, "budget_exceeded"))
            continue
        # Charge attempted input too, even when a decoder rejects it.
        remaining -= selection.size
        try:
            results.append(read_document(selection, byte_budget=selection.size, structured_limits=structured_limits))
        except FileObservationError as exc:
            results.append(ReadFailure(selection, str(exc)))
    return tuple(results)
