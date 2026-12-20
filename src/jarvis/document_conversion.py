"""15.2: explicit lossy, source-labelled text export, not layout conversion."""
from collections.abc import Callable
from dataclasses import dataclass, field
from hashlib import sha256
import json
from pathlib import Path

from .file_documents import (DocumentRead, FileObservationError, SelectedFile,
                             SelectedStructuredPreview, TEXT_PREVIEW_MAX_BYTES, read_document, read_selected_bytes)
from .document_report import observe_workbook_cells
from .image_pdf import IMAGE_INPUT_MAX_BYTES, IMAGE_PDF_MAX_BYTES, IMAGE_SUFFIXES
from .file_changes import ChangeInput, ContentIdentity, FolderIdentity, prepare_create, select_folder_preview


@dataclass(frozen=True, slots=True)
class TextExport:
    data: bytes
    limitations: tuple[str, ...]


def prepare_text_export(document, folder, name, *, byte_budget):
    """Create a new UTF-8 text export; keep original source intact."""
    if not isinstance(document, DocumentRead) or not document.values:
        raise FileObservationError("observed_document_required")
    if not isinstance(name, str) or not name.casefold().endswith(".txt"):
        raise FileObservationError("text_destination_required")
    if type(byte_budget) is not int or byte_budget <= 0:
        raise FileObservationError("invalid_budget")
    limitations = (*document.limitations, "text_export_does_not_preserve_layout")
    out = bytearray()

    def emit(text):
        encoded = (text + "\n").encode("utf-8")
        if len(out) + len(encoded) > byte_budget:
            raise FileObservationError("budget_exceeded")
        out.extend(encoded)

    emit("SOURCE SHA256: " + document.digest)
    emit("LIMITATIONS: " + json.dumps(limitations, ensure_ascii=False))
    for value in document.values:
        # JSON strings keep embedded newlines and control characters from
        # impersonating new source labels in the exported text.
        emit(json.dumps({"location": value.location, "text": value.text},
                        ensure_ascii=False, allow_nan=False))
    payload = TextExport(bytes(out), limitations)
    return prepare_create(folder, name, payload.data, byte_budget=byte_budget), payload


EXPORT_SOURCE_MAX_BYTES = 64 * 1024
EXPORT_MAX_BYTES = 128 * 1024
PDF_PNG_SOURCE_MAX_BYTES = 2 * 1024 * 1024
PDF_PNG_MAX_BYTES = 1_000_000
PDF_PNG_MAX_PIXELS = 2_000_000
OFFICE_PDF_SUFFIXES = (".docx", ".xlsx")
OFFICE_PDF_SOURCE_MAX_BYTES = 2 * 1024 * 1024
OFFICE_PDF_MAX_BYTES = 1_000_000


@dataclass(frozen=True, slots=True)
class PreparedDocumentExport:
    source: ContentIdentity = field(repr=False)
    change: ChangeInput = field(repr=False)
    data: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class SelectedWorkbookCsv:
    source: SelectedFile = field(repr=False)
    sheet: str = field(repr=False)
    decode: Callable = field(repr=False, compare=False)

    def __post_init__(self):
        if (not isinstance(self.source, SelectedFile) or self.source.path.suffix.casefold() != ".xlsx"
                or type(self.sheet) is not str or not 0 < len(self.sheet) <= 31
                or not self.sheet.isprintable() or not self.sheet.strip() or ":" in self.sheet
                or not callable(self.decode)):
            raise FileObservationError("invalid_workbook_export")


def select_workbook_csv(path, sheet, *, decode):
    from .windows_file_effects import observe_read_candidate

    return SelectedWorkbookCsv(observe_read_candidate(Path(path)), sheet, decode)


@dataclass(frozen=True, slots=True)
class SelectedPdfPng:
    source: SelectedFile = field(repr=False)
    page: int
    render: Callable = field(repr=False, compare=False)

    def __post_init__(self):
        if (not isinstance(self.source, SelectedFile) or self.source.path.suffix.casefold() != ".pdf"
                or type(self.page) is not int or not 1 <= self.page <= 100 or not callable(self.render)):
            raise FileObservationError("invalid_pdf_png_selection")


def select_pdf_png(path, page, *, render):
    from .windows_file_effects import observe_read_candidate

    return SelectedPdfPng(observe_read_candidate(Path(path)), page, render)


@dataclass(frozen=True, slots=True)
class SelectedImagePdf:
    source: SelectedFile = field(repr=False)
    convert: Callable = field(repr=False, compare=False)

    def __post_init__(self):
        if (not isinstance(self.source, SelectedFile) or self.source.path.suffix.casefold() not in IMAGE_SUFFIXES
                or not callable(self.convert)):
            raise FileObservationError("invalid_image_pdf_selection")


def select_image_pdf(path, *, convert):
    from .windows_file_effects import observe_read_candidate

    return SelectedImagePdf(observe_read_candidate(Path(path)), convert)


@dataclass(frozen=True, slots=True)
class SelectedOfficePdf:
    source: SelectedFile = field(repr=False)
    convert: Callable[[bytes], bytes] = field(repr=False, compare=False)

    def __post_init__(self):
        if (not isinstance(self.source, SelectedFile) or self.source.path.suffix.casefold() not in OFFICE_PDF_SUFFIXES
                or not 1 <= self.source.size <= OFFICE_PDF_SOURCE_MAX_BYTES or not callable(self.convert)):
            raise FileObservationError("invalid_office_pdf_selection")


def select_office_pdf(path, *, convert):
    from .windows_file_effects import observe_read_candidate

    return SelectedOfficePdf(observe_read_candidate(Path(path)), convert)


@dataclass(frozen=True, slots=True)
class PdfTableWorkbook:
    page: int
    table: int
    source_digest: str = field(repr=False)
    xlsx: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class SelectedPdfTableXlsx:
    source: SelectedFile = field(repr=False)
    page: int
    table: int
    convert: Callable[[bytes, int, int], PdfTableWorkbook] = field(repr=False, compare=False)

    def __post_init__(self):
        if (not isinstance(self.source, SelectedFile) or self.source.path.suffix.casefold() != ".pdf"
                or not 1 <= self.source.size <= PDF_PNG_SOURCE_MAX_BYTES
                or type(self.page) is not int or not 1 <= self.page <= 100
                or type(self.table) is not int or not 1 <= self.table <= 16 or not callable(self.convert)):
            raise FileObservationError("invalid_pdf_table_selection")


def select_pdf_table_xlsx(path, page, table, *, convert):
    from .windows_file_effects import observe_read_candidate

    return SelectedPdfTableXlsx(observe_read_candidate(Path(path)), page, table, convert)


@dataclass(frozen=True, slots=True)
class PdfEditableDocx:
    source_digest: str = field(repr=False)
    docx: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class SelectedPdfDocx:
    source: SelectedFile = field(repr=False)
    convert: Callable[[bytes], PdfEditableDocx] = field(repr=False, compare=False)

    def __post_init__(self):
        if (not isinstance(self.source, SelectedFile) or self.source.path.suffix.casefold() != ".pdf"
                or not 1 <= self.source.size <= PDF_PNG_SOURCE_MAX_BYTES or not callable(self.convert)):
            raise FileObservationError("invalid_pdf_docx_selection")


def select_pdf_docx(path, *, convert):
    from .windows_file_effects import observe_read_candidate

    return SelectedPdfDocx(observe_read_candidate(Path(path)), convert)


def export_suffix(source):
    if isinstance(source, SelectedPdfDocx):
        return ".docx"
    if isinstance(source, SelectedPdfTableXlsx):
        return ".xlsx"
    if isinstance(source, (SelectedImagePdf, SelectedOfficePdf)):
        return ".pdf"
    if isinstance(source, SelectedPdfPng):
        return ".png"
    if isinstance(source, SelectedWorkbookCsv):
        return ".csv"
    if isinstance(source, SelectedStructuredPreview):
        return ".txt"
    if isinstance(source, SelectedFile) and source.path.suffix.casefold() == ".csv":
        return ".xlsx"
    raise FileObservationError("unsupported_document_export")


@dataclass(slots=True)
class DocumentExportSelection:
    source: SelectedStructuredPreview | SelectedFile | SelectedWorkbookCsv | SelectedPdfPng | SelectedImagePdf | SelectedOfficePdf | SelectedPdfTableXlsx | SelectedPdfDocx = field(repr=False)
    folder: FolderIdentity = field(repr=False)
    name: str = field(repr=False)
    observed: ContentIdentity | None = field(init=False, default=None, repr=False)

    @property
    def path(self):
        return self.folder.path / self.name


def bind_export_destination(source, destination):
    target = Path(destination)
    if not target.is_absolute() or ".." in target.parts or target.suffix.casefold() != export_suffix(source):
        raise FileObservationError("document_export_destination_required")
    folder = select_folder_preview(target.parent)
    if isinstance(source, (SelectedOfficePdf, SelectedPdfTableXlsx, SelectedPdfDocx)):
        # Validate the new target without starting the optional converter.
        prepare_create(folder, target.name, b"", byte_budget=0)
    return DocumentExportSelection(source, folder, target.name)


def prepare_selected_export(selection, destination, *, folder=None):
    """Prepare one explicit conversion without writing or granting authority."""
    target = Path(destination)
    if not target.is_absolute() or ".." in target.parts:
        raise FileObservationError("absolute_export_destination_required")
    suffix = target.suffix.casefold()
    if isinstance(selection, SelectedPdfDocx) and suffix == ".docx":
        if folder is None:
            folder = select_folder_preview(target.parent)
        elif not isinstance(folder, FolderIdentity) or folder.path != target.parent:
            raise FileObservationError("document_export_destination_required")
        prepare_create(folder, target.name, b"", byte_budget=0)
        raw = read_selected_bytes(selection.source, byte_budget=PDF_PNG_SOURCE_MAX_BYTES)
        if not raw.startswith(b"%PDF-"):
            raise FileObservationError("invalid_pdf_docx_source")
        digest = sha256(raw).hexdigest()
        result = selection.convert(raw)
        if (type(result) is not PdfEditableDocx or type(result.source_digest) is not str
                or result.source_digest != digest or type(result.docx) is not bytes
                or not 4 < len(result.docx) <= EXPORT_MAX_BYTES or not result.docx.startswith(bytes.fromhex("504b0304"))):
            raise FileObservationError("invalid_pdf_docx_output")
        change = prepare_create(folder, target.name, result.docx, byte_budget=EXPORT_MAX_BYTES)
        return PreparedDocumentExport(ContentIdentity(selection.source, digest), change, result.docx)
    if isinstance(selection, SelectedPdfTableXlsx) and suffix == ".xlsx":
        if folder is None:
            folder = select_folder_preview(target.parent)
        elif not isinstance(folder, FolderIdentity) or folder.path != target.parent:
            raise FileObservationError("document_export_destination_required")
        prepare_create(folder, target.name, b"", byte_budget=0)
        raw = read_selected_bytes(selection.source, byte_budget=PDF_PNG_SOURCE_MAX_BYTES)
        if not raw.startswith(b"%PDF-"):
            raise FileObservationError("invalid_pdf_table_source")
        digest = sha256(raw).hexdigest()
        result = selection.convert(raw, selection.page, selection.table)
        if (type(result) is not PdfTableWorkbook or type(result.page) is not int
                or type(result.table) is not int or (result.page, result.table) != (selection.page, selection.table)
                or type(result.source_digest) is not str or result.source_digest != digest
                or type(result.xlsx) is not bytes or not 4 < len(result.xlsx) <= EXPORT_MAX_BYTES
                or not result.xlsx.startswith(bytes.fromhex("504b0304"))):
            raise FileObservationError("invalid_pdf_table_output")
        change = prepare_create(folder, target.name, result.xlsx, byte_budget=EXPORT_MAX_BYTES)
        return PreparedDocumentExport(ContentIdentity(selection.source, digest), change, result.xlsx)
    if isinstance(selection, SelectedOfficePdf) and suffix == ".pdf":
        if folder is None:
            folder = select_folder_preview(target.parent)
        elif not isinstance(folder, FolderIdentity) or folder.path != target.parent:
            raise FileObservationError("document_export_destination_required")
        prepare_create(folder, target.name, b"", byte_budget=OFFICE_PDF_MAX_BYTES)
        raw = read_selected_bytes(selection.source, byte_budget=OFFICE_PDF_SOURCE_MAX_BYTES)
        if not raw.startswith(b"PK\x03\x04"):
            raise FileObservationError("invalid_office_pdf_source")
        pdf = selection.convert(raw)
        # Structural rendering/reopen proof belongs to the isolated converter,
        # not to a PDF parser on the host. This is only the outer byte envelope.
        if (type(pdf) is not bytes or not 16 <= len(pdf) <= OFFICE_PDF_MAX_BYTES
                or not pdf.startswith((b"%PDF-1.", b"%PDF-2."))
                or not pdf.rstrip(b"\r\n").endswith(b"%%EOF")):
            raise FileObservationError("invalid_office_pdf_output")
        change = prepare_create(folder, target.name, pdf, byte_budget=OFFICE_PDF_MAX_BYTES)
        return PreparedDocumentExport(ContentIdentity(selection.source, sha256(raw).hexdigest()), change, pdf)
    if isinstance(selection, SelectedImagePdf) and suffix == ".pdf":
        from .image_pdf import ObservedImagePdf

        observation = selection.convert(selection.source)
        if not isinstance(observation, ObservedImagePdf) or observation.source != selection.source:
            raise FileObservationError("invalid_image_pdf_export")
        return prepare_image_pdf_export(observation, target, folder=folder)
    if isinstance(selection, SelectedPdfPng) and suffix == ".png":
        from .pdf_raster import PageRaster

        raster = selection.render(selection.source, selection.page)
        if not isinstance(raster, PageRaster) or raster.source != selection.source:
            raise FileObservationError("invalid_pdf_export_raster")
        return prepare_pdf_png_export(raster, target, page=selection.page, folder=folder)
    if isinstance(selection, SelectedWorkbookCsv) and suffix == ".csv":
        from .structured_documents import StructuredLimits
        from .workbook_conversion import prepare_workbook_csv

        document = observe_workbook_cells(selection.source, selection.decode)
        writer = prepare_workbook_csv
        options = {"sheet": selection.sheet, "output_budget": EXPORT_MAX_BYTES,
                   "limits": StructuredLimits(4_000_000, 512, 8192, 65536, 8)}
    elif isinstance(selection, SelectedStructuredPreview) and suffix == ".txt":
        document = selection.observe()
        writer = prepare_text_export
        options = {"byte_budget": EXPORT_MAX_BYTES}
    elif (isinstance(selection, SelectedFile) and selection.path.suffix.casefold() == ".csv"
          and suffix == ".xlsx"):
        from .structured_documents import StructuredLimits
        from .workbook_conversion import prepare_csv_workbook

        document = read_document(selection, byte_budget=EXPORT_SOURCE_MAX_BYTES)
        writer = prepare_csv_workbook
        options = {"output_budget": EXPORT_MAX_BYTES,
                   "limits": StructuredLimits(4_000_000, 256, 8192, 65536, 1)}
    else:
        raise FileObservationError("unsupported_document_export")
    if folder is None:
        folder = select_folder_preview(target.parent)
    elif not isinstance(folder, FolderIdentity) or folder.path != target.parent:
        raise FileObservationError("document_export_destination_required")
    change, payload = writer(document, folder, target.name, **options)
    return PreparedDocumentExport(ContentIdentity(document.source, document.digest), change, payload.data)


def prepare_pdf_png_export(raster, destination, *, page, folder=None):
    """Prepare one explicitly selected, previously verified page raster."""
    from .pdf_raster import PageRaster

    target = Path(destination)
    if not target.is_absolute() or ".." in target.parts or target.suffix.casefold() != ".png":
        raise FileObservationError("png_export_destination_required")
    if (not isinstance(raster, PageRaster) or type(page) is not int or page <= 0 or raster.page != page
            or not isinstance(raster.source, SelectedFile) or raster.source.path.suffix.casefold() != ".pdf"
            or not 1 <= raster.source.size <= PDF_PNG_SOURCE_MAX_BYTES
            or type(raster.source_digest) is not str or len(raster.source_digest) != 64
            or any(ch not in "0123456789abcdef" for ch in raster.source_digest)
            or type(raster.width) is not int or type(raster.height) is not int
            or min(raster.width, raster.height) <= 0 or raster.width * raster.height > PDF_PNG_MAX_PIXELS
            or type(raster.png) is not bytes or not 33 <= len(raster.png) <= PDF_PNG_MAX_BYTES
            or raster.png[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            or int.from_bytes(raster.png[16:20], "big") != raster.width
            or int.from_bytes(raster.png[20:24], "big") != raster.height):
        raise FileObservationError("invalid_pdf_export_raster")
    if folder is None:
        folder = select_folder_preview(target.parent)
    elif not isinstance(folder, FolderIdentity) or folder.path != target.parent:
        raise FileObservationError("document_export_destination_required")
    change = prepare_create(folder, target.name, raster.png, byte_budget=PDF_PNG_MAX_BYTES)
    return PreparedDocumentExport(ContentIdentity(raster.source, raster.source_digest), change, raster.png)


def prepare_image_pdf_export(observation, destination, *, folder=None):
    """Accept only an image PDF already checked in the isolated codec."""
    from .image_pdf import IMAGE_PDF_MAX_PIXELS, ImagePdf, ObservedImagePdf

    target = Path(destination)
    if not target.is_absolute() or ".." in target.parts or target.suffix.casefold() != ".pdf":
        raise FileObservationError("image_pdf_destination_required")
    if (not isinstance(observation, ObservedImagePdf) or not isinstance(observation.source, SelectedFile)
            or observation.source.path.suffix.casefold() not in IMAGE_SUFFIXES
            or not 1 <= observation.source.size <= IMAGE_INPUT_MAX_BYTES
            or not isinstance(observation.artifact, ImagePdf)):
        raise FileObservationError("invalid_image_pdf_export")
    artifact = observation.artifact
    if (type(artifact.width) is not int or type(artifact.height) is not int
            or min(artifact.width, artifact.height) <= 0 or artifact.width * artifact.height > IMAGE_PDF_MAX_PIXELS
            or type(artifact.source_digest) is not str or len(artifact.source_digest) != 64
            or any(ch not in "0123456789abcdef" for ch in artifact.source_digest)
            or type(artifact.pdf) is not bytes or not artifact.pdf.startswith(b"%PDF-1.4")
            or not artifact.pdf.endswith(b"%%EOF\n")):
        raise FileObservationError("invalid_image_pdf_export")
    if folder is None:
        folder = select_folder_preview(target.parent)
    elif not isinstance(folder, FolderIdentity) or folder.path != target.parent:
        raise FileObservationError("document_export_destination_required")
    change = prepare_create(folder, target.name, artifact.pdf, byte_budget=IMAGE_PDF_MAX_BYTES)
    return PreparedDocumentExport(ContentIdentity(observation.source, artifact.source_digest), change, artifact.pdf)


def save_selected_export(binding, *, admit):
    """Only a still-verified source and the exact admitted output can be saved."""
    from .windows_file_effects import execute_candidate

    if not isinstance(binding, PreparedDocumentExport) or not callable(admit):
        raise FileObservationError("document_export_binding_required")

    png = (binding.change.output_path.suffix.casefold() == ".png"
           and binding.source.selection.path.suffix.casefold() == ".pdf")
    image_pdf = (binding.change.output_path.suffix.casefold() == ".pdf"
                 and binding.source.selection.path.suffix.casefold() in IMAGE_SUFFIXES)
    office_pdf = (binding.change.output_path.suffix.casefold() == ".pdf"
                and binding.source.selection.path.suffix.casefold() in OFFICE_PDF_SUFFIXES)
    if office_pdf:
        source_budget, output_budget = OFFICE_PDF_SOURCE_MAX_BYTES, OFFICE_PDF_MAX_BYTES
    elif png:
        source_budget, output_budget = PDF_PNG_SOURCE_MAX_BYTES, PDF_PNG_MAX_BYTES
    elif (binding.change.output_path.suffix.casefold() in (".xlsx", ".docx")
          and binding.source.selection.path.suffix.casefold() == ".pdf"):
        source_budget, output_budget = PDF_PNG_SOURCE_MAX_BYTES, EXPORT_MAX_BYTES
    elif image_pdf:
        source_budget, output_budget = IMAGE_INPUT_MAX_BYTES, IMAGE_PDF_MAX_BYTES
    else:
        source_budget, output_budget = EXPORT_SOURCE_MAX_BYTES, EXPORT_MAX_BYTES

    def source_current():
        data = read_selected_bytes(binding.source.selection, byte_budget=source_budget)
        return sha256(data).hexdigest() == binding.source.digest

    if not source_current():
        raise FileObservationError("document_export_source_changed")

    def fence(actual):
        if actual != binding.change or not admit(str(actual.output_path)):
            return False
        return source_current()

    observed = execute_candidate(binding.change, data=binding.data, byte_budget=output_budget,
                                 fence=fence)
    return observed.output


def reopen_selected_export(saved):
    """Read exact saved identity and bytes; never silently open a replacement."""
    if not isinstance(saved, ContentIdentity) or saved.selection.path.suffix.casefold() not in (".txt", ".xlsx", ".csv", ".png", ".pdf", ".docx"):
        raise FileObservationError("document_export_identity_required")
    suffix = saved.selection.path.suffix.casefold()
    budget = {".png": PDF_PNG_MAX_BYTES, ".pdf": max(IMAGE_PDF_MAX_BYTES, OFFICE_PDF_MAX_BYTES)}.get(suffix, EXPORT_MAX_BYTES)
    data = read_selected_bytes(saved.selection, byte_budget=budget)
    if sha256(data).hexdigest() != saved.digest:
        raise FileObservationError("document_export_output_changed")
    return data


def read_saved_document_export(saved):
    data = reopen_selected_export(saved)
    if saved.selection.path.suffix.casefold() == ".docx":
        return "Word dosyas\u0131 yeniden okunarak do\u011fruland\u0131."
    if saved.selection.path.suffix.casefold() == ".pdf":
        return "PDF dosyas\u0131 yeniden okunarak do\u011fruland\u0131."
    if saved.selection.path.suffix.casefold() == ".png":
        return "PNG dosyas\u0131 yeniden okunarak do\u011fruland\u0131."
    if saved.selection.path.suffix.casefold() == ".csv":
        return "CSV dosyası yeniden okunarak doğrulandı."
    if saved.selection.path.suffix.casefold() == ".xlsx":
        return "Excel dosyası yeniden okunarak doğrulandı."
    lines = ["Metin dosyası yeniden okunarak doğrulandı."]
    remaining = TEXT_PREVIEW_MAX_BYTES - len(lines[0].encode("utf-8")) - 64
    for row in data.decode("utf-8").split("\n")[2:]:
        if not row:
            continue
        value = json.loads(row)
        label = f"{value['location']}: {value['text']}"
        size = len(label.encode("utf-8")) + 1
        if size > remaining:
            lines.append("(Gösterim sınırı: devamı dosyada.)")
            break
        lines.append(label)
        remaining -= size
    return "\n".join(lines)
