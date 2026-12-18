"""15.2 candidate document codecs, explicitly enabled in isolated preparation.

Not a production sandbox. Office container preflight and output limits are not
a bound on parser CPU/RAM. Actual Windows worker isolation remains mandatory.
No auto-install, external fetch, macro execution, formula evaluation or OCR.
"""
from dataclasses import dataclass
from io import BytesIO
from zipfile import ZipFile, BadZipFile

from .file_documents import FileObservationError, SourceValue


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
        if suffix == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(BytesIO(raw), strict=True)
            if reader.is_encrypted:
                raise FileObservationError("encrypted_document")
            if len(reader.pages) > limits.pages:
                raise FileObservationError("page_budget_exceeded")
            for number, page in enumerate(reader.pages, 1):
                text = page.extract_text() or ""
                if text.strip():
                    emit(f"page:{number}", text)
                else:
                    limitations.append(f"page:{number}:no_extracted_text_ocr_or_blank")
            if not values:
                raise FileObservationError("no_extracted_text_ocr_or_blank")
            limitations.append("pdf_text_layer_only_visual_content_not_verified")
        elif suffix == ".docx":
            _office_preflight(raw, limits)
            from docx import Document
            from docx.text.paragraph import Paragraph
            doc = Document(BytesIO(raw))
            for number, block in enumerate(doc.iter_inner_content(), 1):
                if isinstance(block, Paragraph):
                    emit(f"body:block:{number}:paragraph", block.text)
                else:
                    for row_no, row in enumerate(block.rows, 1):
                        for col_no, cell in enumerate(row.cells, 1):
                            emit(f"body:block:{number}:row:{row_no}:column:{col_no}", cell.text)
            limitations.append("docx_body_only_layout_nested_tables_headers_not_verified")
        elif suffix == ".xlsx":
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
