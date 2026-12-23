"""Stage 15 domain preparation: selected local inputs and source-bearing reads.

Not a runtime entry point or permission authority. The future Core-bound worker
must supply trusted selections, a live lease and a resource budget. These
portable checks are not a Windows handle-relative confinement guarantee.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import islice
from pathlib import Path
from unicodedata import normalize
import csv
import io
import os
import stat
import sys


def local_search_key(value):
    return normalize("NFC", value).casefold().replace("i\u0307", "i").replace("\u0131", "i")


def ocr_search_key(value):
    return normalize("NFC", value).lower().replace("i\u0307", "i").replace("\u0131", "i")


class FileObservationError(ValueError):
    """A selected file could not be observed reliably."""


class DocumentIsolationUnavailable(FileObservationError):
    """A structured reader refused to execute without isolation evidence."""


DOCUMENT_ISOLATION_UNAVAILABLE = "document_isolation_unavailable"


@dataclass(frozen=True, slots=True)
class SelectedFile:
    path: Path
    device: int
    inode: int
    size: int
    modified_ns: int
    changed_ns: int


@dataclass(frozen=True, slots=True)
class SourceValue:
    location: str
    text: str
    kind: str = "text"


@dataclass(frozen=True, slots=True)
class DocumentRead:
    source: SelectedFile
    digest: str
    values: tuple[SourceValue, ...]
    limitations: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReadFailure:
    source: SelectedFile
    reason: str


def _checked_stat(path):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
        raise FileObservationError("linked_or_reparse_path")
    return info


def _observe(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise FileObservationError("absolute_selection_required")
    for parent in reversed(path.parents):
        if not stat.S_ISDIR(_checked_stat(parent).st_mode):
            raise FileObservationError("invalid_parent")
    info = _checked_stat(path)
    if not stat.S_ISREG(info.st_mode):
        raise FileObservationError("not_regular_file")
    return _identity(path, info)


def _identity(path, info):
    if not stat.S_ISREG(info.st_mode) or not info.st_ino:
        raise FileObservationError("file_identity_unavailable")
    return SelectedFile(path, info.st_dev, info.st_ino, info.st_size,
                        info.st_mtime_ns, info.st_ctime_ns)


def select_file(path):
    """Observe an explicit selection; never infer a selection from model text."""
    try:
        return _observe(path)
    except OSError as exc:
        raise FileObservationError("selection_unavailable") from exc


TEXT_PREVIEW_MAX_BYTES = 16 * 1024
TEXT_PREVIEW_SUFFIXES = frozenset((".txt", ".md", ".csv"))


def select_text_preview(path):
    path = Path(path)
    if path.suffix.lower() not in TEXT_PREVIEW_SUFFIXES:
        raise FileObservationError("unsupported_preview_format")
    if sys.platform == "win32":
        from .windows_file_effects import observe_read_candidate
        return observe_read_candidate(path)
    return select_file(path)


def read_text_preview(selection, *, byte_budget=TEXT_PREVIEW_MAX_BYTES):
    if not isinstance(selection, SelectedFile) or selection.path.suffix.lower() not in TEXT_PREVIEW_SUFFIXES:
        raise FileObservationError("unsupported_preview_format")
    try:
        text = read_selected_bytes(selection, byte_budget=byte_budget).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FileObservationError("unsupported_preview_encoding") from exc
    if not _valid_preview_characters(text):
        raise FileObservationError("unsupported_preview_text")
    return text


def _valid_preview_characters(text):
    return all(ch.isprintable() or ch in "\r\n\t" for ch in text)


def valid_text_preview(text):
    return (type(text) is str and len(text.encode("utf-8")) <= TEXT_PREVIEW_MAX_BYTES
            and _valid_preview_characters(text))


def display_name(name):
    return "".join(ch if ch.isprintable() else f"\\u{ord(ch):04x}" for ch in name)


@dataclass(frozen=True, slots=True)
class PdfTextMatches:
    matches: tuple[SourceValue, ...]
    page_count: int
    unsearched_pages: int
    more_matches: bool


PDF_INDEX_TEXT_BYTES = 512 * 1024
PDF_INDEX_RECEIPT_BYTES = 2 * 1024 * 1024
PDF_OCR_SUMMARY_BYTES = 16 * 1024 * 1024
PDF_TEXT_RANGE_MAX_PAGES = 8


def checked_pdf_page_range(first, last):
    if (type(first) is not int or type(last) is not int or not 1 <= first <= last <= 200
            or last - first >= PDF_TEXT_RANGE_MAX_PAGES):
        raise FileObservationError("invalid_pdf_text_range")
    return first, last


def checked_pdf_index_pages(pages):
    """Only a complete bounded text layer can exclude a candidate document."""
    if (type(pages) is not tuple or not 1 <= len(pages) <= 200
            or any(type(page) is not str or not page.strip() or len(page) > 16384
                   or any(not char.isprintable() and char not in "\n\t" for char in page)
                   for page in pages)
            or sum(len(page.encode("utf-8")) for page in pages) > PDF_INDEX_TEXT_BYTES):
        raise FileObservationError("pdf_index_incomplete")
    return pages


@dataclass(frozen=True, slots=True)
class LocalStructuredPreview:
    """Explicitly provisioned bounded decoder; no default runtime backend."""

    decode: Callable[[str, bytes], tuple[SourceValue, ...]]
    pdf_search: Callable[[SelectedFile, str], str] | None = None
    pdf_full_search: Callable[[SelectedFile, str, Callable[[], bool], Callable[[int, int], None]], str] | None = None
    pdf_folder_search: Callable[[bytes, str | tuple[str, ...]], PdfTextMatches | tuple[int, PdfTextMatches]] | None = None
    pdf_folder_index: Callable[[bytes], tuple[str, ...]] | None = None
    pdf_summary_ocr: Callable[[bytes, str, Callable[[], bool], Callable[[int, int], None]], tuple[str, ...]] | None = None

    pdf_page_read: Callable[[bytes, int], str | None] | None = None
    pdf_range_read: Callable[[bytes, int, int], tuple[str | None, ...]] | None = None

    def supports(self, path):
        return Path(path).suffix.casefold() in (".pdf", ".xlsx")

    def _select_source(self, path):
        path = Path(path)
        if not self.supports(path):
            raise FileObservationError("unsupported_preview_format")
        if sys.platform == "win32":
            from .windows_file_effects import observe_read_candidate
            source = observe_read_candidate(path)
        else:
            source = select_file(path)
        return source


    def select(self, path):
        return SelectedStructuredPreview(self._select_source(path), self)

    def select_summary(self, path, *, whole_pdf=False, ocr_focus="", cancelled=None, progress=None):
        if ocr_focus:
            if (whole_pdf or Path(path).suffix.casefold() != ".pdf" or self.pdf_summary_ocr is None
                    or not isinstance(ocr_focus, str) or not 1 <= len(ocr_focus.strip()) <= 160
                    or not ocr_focus.isprintable()):
                raise FileObservationError("pdf_ocr_summary_unavailable")
            return SelectedStructuredPreview(self._select_source(path), self, ocr_focus=ocr_focus.strip(),
                                             cancelled=cancelled, progress=progress)
        if not whole_pdf:
            return self.select(path)
        if Path(path).suffix.casefold() != ".pdf" or self.pdf_folder_index is None:
            raise FileObservationError("pdf_text_summary_unavailable")
        return SelectedStructuredPreview(self._select_source(path), self, whole_pdf=True)

    def select_pdf_range(self, path, first, last):
        if self.pdf_range_read is not None and Path(path).suffix.casefold() == ".pdf":
            source = self._select_source(path)
        else:
            source = self.select_summary(path, whole_pdf=True).source
        return SelectedStructuredPreview(source, self, whole_pdf=True,
                                         page_range=checked_pdf_page_range(first, last))

    def select_pdf(self, path, query):
        if self.pdf_search is None:
            raise FileObservationError("pdf_search_unavailable")
        return SelectedPdfSearch(self._select_source(path), query, self.pdf_search)

    def select_pdf_full(self, path, query, cancelled, progress, *, use_index=False):
        if self.pdf_full_search is None:
            raise FileObservationError("pdf_full_search_unavailable")
        def run(source, text, **options):
            return self.pdf_full_search(source, text, cancelled, progress, **options)
        return SelectedPdfSearch(self._select_source(path), query, run, use_index=use_index)


@dataclass(frozen=True, slots=True)
class SelectedPdfSearch:
    source: SelectedFile = field(repr=False)
    query: str = field(repr=False)
    search: Callable[[SelectedFile, str], str] = field(repr=False)
    use_index: bool = False
    index_path: Path | None = field(default=None, repr=False)

    def __post_init__(self):
        if not isinstance(self.source, SelectedFile) or self.source.path.suffix.casefold() != ".pdf":
            raise FileObservationError("selected_pdf_required")
        if (not isinstance(self.query, str) or not 1 <= len(self.query.strip()) <= 160
                or not self.query.isprintable() or not callable(self.search)):
            raise FileObservationError("invalid_pdf_search_query")

    def read(self):
        if self.use_index and self.index_path is None:
            raise FileObservationError("document_index_profile_unavailable")
        options = {"index_path": self.index_path} if self.use_index else {}
        result = self.search(self.source, self.query.strip(), **options)
        if type(result) is not str:
            raise FileObservationError("invalid_pdf_search_result")
        labeled = f"{display_name(self.source.path.name)}\n{result}"
        if not valid_text_preview(labeled):
            raise FileObservationError("invalid_pdf_search_result")
        return labeled


@dataclass(slots=True)
class SelectedSummaryPreview:
    selection: "SelectedStructuredPreview" = field(repr=False)
    focus: str = field(default="", repr=False)
    observed: "DocumentRead | None" = field(default=None, init=False, repr=False)

    def read(self):
        self.observed = self.selection.observe()
        return "Belgenin seçili kısmı okundu."


STRUCTURED_PREVIEW_MAX_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class SelectedStructuredPreview:
    source: SelectedFile
    reader: LocalStructuredPreview
    whole_pdf: bool = False
    ocr_focus: str = field(default="", repr=False)
    cancelled: Callable[[], bool] | None = field(default=None, repr=False)
    progress: Callable[[int, int], None] | None = field(default=None, repr=False)
    page_range: tuple[int, int] | None = None

    def observe(self):
        path = self.source.path
        if self.page_range is not None and (not self.whole_pdf or self.ocr_focus):
            raise FileObservationError("invalid_pdf_text_range")
        if not self.reader.supports(path):
            raise FileObservationError("unsupported_preview_format")
        if self.ocr_focus:
            if path.suffix.casefold() != ".pdf" or self.reader.pdf_summary_ocr is None or self.whole_pdf:
                raise FileObservationError("pdf_ocr_summary_unavailable")
            cancelled = self.cancelled or (lambda: False)
            if cancelled():
                raise FileObservationError("pdf_ocr_summary_cancelled")
            raw = read_selected_bytes(self.source, byte_budget=PDF_OCR_SUMMARY_BYTES)
            pages = self.reader.pdf_summary_ocr(raw, self.ocr_focus, cancelled, self.progress)
            if cancelled():
                raise FileObservationError("pdf_ocr_summary_cancelled")
            pages = checked_pdf_index_pages(pages)
            if read_selected_bytes(self.source, byte_budget=PDF_OCR_SUMMARY_BYTES) != raw:
                raise FileObservationError("selection_changed")
            values = tuple(SourceValue(f"page:{i}", page, "ocr") for i, page in enumerate(pages, 1))
            return DocumentRead(self.source, sha256(raw).hexdigest(), values,
                                ("selected_pdf_full_ocr", "ocr_estimate_not_verified_transcription"))
        if self.page_range is not None and self.reader.pdf_range_read is not None:
            if path.suffix.casefold() != ".pdf":
                raise FileObservationError("invalid_pdf_text_range")
            first, last = checked_pdf_page_range(*self.page_range)
            budget = 2 * 1024 * 1024
            raw = read_selected_bytes(self.source, byte_budget=budget)
            pages = self.reader.pdf_range_read(raw, first, last)
            if (type(pages) is not tuple or len(pages) != last - first + 1
                    or any(page is not None and (not valid_text_preview(page) or not page.strip())
                           for page in pages)):
                raise FileObservationError("pdf_text_range_incomplete")
            if read_selected_bytes(self.source, byte_budget=budget) != raw:
                raise FileObservationError("selection_changed")
            values = tuple(SourceValue(f"page:{i}", page or "", "error" if page is None else "text")
                           for i, page in enumerate(pages, first))
            return DocumentRead(self.source, sha256(raw).hexdigest(), values, ("selected_pdf_text_range",))
        if self.whole_pdf:
            if path.suffix.casefold() != ".pdf" or self.reader.pdf_folder_index is None:
                raise FileObservationError("pdf_text_summary_unavailable")
            budget = 2 * 1024 * 1024
            raw = read_selected_bytes(self.source, byte_budget=budget)
            pages = checked_pdf_index_pages(self.reader.pdf_folder_index(raw))
            if read_selected_bytes(self.source, byte_budget=budget) != raw:
                raise FileObservationError("selection_changed")
            if self.page_range is not None:
                first, last = checked_pdf_page_range(*self.page_range)
                if last > len(pages):
                    raise FileObservationError("pdf_text_range_outside_document")
                values = tuple(SourceValue(f"page:{i}", pages[i - 1]) for i in range(first, last + 1))
                return DocumentRead(self.source, sha256(raw).hexdigest(), values, ("selected_pdf_text_range",))
            values = tuple(SourceValue(f"page:{i}", page) for i, page in enumerate(pages, 1))
            return DocumentRead(self.source, sha256(raw).hexdigest(), values, ("selected_pdf_text_layer",))
        raw = read_selected_bytes(self.source, byte_budget=STRUCTURED_PREVIEW_MAX_BYTES)
        values = self.reader.decode(path.suffix.casefold(), raw)
        if type(values) is not tuple or not 1 <= len(values) <= 32:
            raise FileObservationError("invalid_structured_preview")
        for item in values:
            if (type(item) is not SourceValue or type(item.location) is not str
                    or not 1 <= len(item.location) <= 160 or not item.location.isprintable()
                    or not valid_text_preview(item.text)):
                raise FileObservationError("invalid_structured_preview")
        limitations = ("selected_structured_preview_only",)
        if any(item.kind == "ocr" for item in values):
            limitations += ("ocr_estimate_not_verified_transcription",)
        if read_selected_bytes(self.source, byte_budget=STRUCTURED_PREVIEW_MAX_BYTES) != raw:
            raise FileObservationError("selection_changed")
        return DocumentRead(self.source, sha256(raw).hexdigest(), values, limitations)

    def read(self):
        values = self.observe().values
        if self.page_range is not None:
            head = f"PDF metin d\u00f6k\u00fcm\u00fc: {display_name(self.source.path.name)} (OCR yok, model yok)"
            unavailable = "[Metin okunamad\u0131]"
            result = "\n\n".join((head, *(f"Sayfa {item.location[5:]}: "
                                          f"{unavailable if item.kind == 'error' else item.text}"
                                          for item in values)))
        else:
            result = "\n".join(f"{item.location}: {item.text}" for item in values)
        if not valid_text_preview(result):
            raise FileObservationError("invalid_structured_preview")
        return result


def inventory(folder, *, max_entries=None):
    """Observe immediate regular children; report rejected entries separately."""
    if max_entries is not None and (type(max_entries) is not int or max_entries < 1):
        raise FileObservationError("invalid_inventory_limit")
    root = Path(folder)
    if not root.is_absolute() or ".." in root.parts:
        raise FileObservationError("absolute_selection_required")
    try:
        for parent in (*reversed(root.parents), root):
            if not stat.S_ISDIR(_checked_stat(parent).st_mode):
                raise FileObservationError("invalid_folder")
        before = _checked_stat(root)
        files, rejected = [], []
        with os.scandir(root) as entries:
            names = [entry.name for entry in (entries if max_entries is None else islice(entries, max_entries + 1))]
        if max_entries is not None and len(names) > max_entries:
            raise FileObservationError("inventory_limit_exceeded")
        for name in sorted(names, key=lambda item: (item.casefold(), item)):
            child = root / name
            try:
                info = _checked_stat(child)
                if stat.S_ISREG(info.st_mode):
                    files.append(_identity(child, info))
                else:
                    rejected.append((child.name, "not_regular_file"))
            except (OSError, FileObservationError):
                rejected.append((child.name, "unavailable_or_linked"))
        after = _checked_stat(root)
        if (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_dev, after.st_ino, after.st_mtime_ns, after.st_ctime_ns):
            raise FileObservationError("folder_changed")
        return tuple(files), tuple(rejected)
    except OSError as exc:
        raise FileObservationError("inventory_unavailable") from exc


def read_selected_bytes(selection, *, byte_budget):
    """Observe selected bytes without interpreting a document format."""
    if not isinstance(selection, SelectedFile):
        raise FileObservationError("selection_required")
    if type(byte_budget) is not int or byte_budget < 0:
        raise FileObservationError("invalid_budget")
    if selection.size > byte_budget:
        raise FileObservationError("budget_exceeded")
    try:
        if sys.platform == "win32":
            # Same native handle traversal and identity check as file effects.
            # Import lazily: the native adapter also uses these domain types.
            from .windows_file_effects import read_candidate
            return read_candidate(selection)
        if _observe(selection.path) != selection:
            raise FileObservationError("selection_changed")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        flags |= getattr(os, "O_NONBLOCK", 0)
        fd = os.open(selection.path, flags)
        try:
            if _identity(selection.path, os.fstat(fd)) != selection:
                raise FileObservationError("selection_changed")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(selection.size + 1)
            if (_identity(selection.path, os.fstat(fd)) != selection
                    or len(raw) != selection.size or _observe(selection.path) != selection):
                raise FileObservationError("selection_changed")
        finally:
            os.close(fd)
    except OSError as exc:
        raise FileObservationError("read_unavailable") from exc
    return raw


def _read_csv_rows(text):
    def records(delimiter):
        return list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True))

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
        from .structured_documents import decode_structured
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
