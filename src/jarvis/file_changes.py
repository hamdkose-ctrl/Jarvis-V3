"""15.4/15.5: typed file effect inputs and evidence preparation.

These functions do not perform changes, grant permission or commit success.
The Core-bound Windows adapter must hold verified handles and a live lease,
record intent before the physical call, and validate the actual result.
"""
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
from enum import StrEnum
import re
import stat
import sys

from .file_documents import (DocumentIsolationUnavailable, FileObservationError, LocalStructuredPreview, PdfTextMatches,
                             SelectedFile, SourceValue, STRUCTURED_PREVIEW_MAX_BYTES,
                             TEXT_PREVIEW_MAX_BYTES, TEXT_PREVIEW_SUFFIXES, _checked_stat,
                             checked_pdf_index_pages, display_name, inventory, local_search_key, read_selected_bytes, read_text_preview,
                             select_file, valid_text_preview)


class ChangeKind(StrEnum):
    CREATE = "create"
    MOVE = "move"
    RENAME = "rename"
    QUARANTINE = "quarantine"
    RESTORE = "restore"


@dataclass(frozen=True, slots=True)
class FolderIdentity:
    path: Path
    device: int
    inode: int


@dataclass(frozen=True, slots=True)
class ContentIdentity:
    selection: SelectedFile
    digest: str


@dataclass(frozen=True, slots=True)
class ChangeInput:
    kind: ChangeKind
    source: ContentIdentity | None
    destination: FolderIdentity
    name: str
    digest: str
    size: int
    source_folder: FolderIdentity | None = None

    @property
    def output_path(self):
        return self.destination.path / self.name


@dataclass(frozen=True, slots=True)
class ChangeObservation:
    change: ChangeInput
    output: ContentIdentity


FILE_MOVE_MAX_BYTES = 16 * 1024 * 1024
RELOCATION_SUFFIXES = frozenset((".txt", ".md", ".csv", ".pdf", ".docx", ".xlsx"))


def select_relocation_source(path):
    """Identify one supported document without interpreting its contents."""
    path = Path(path)
    if path.suffix.casefold() not in RELOCATION_SUFFIXES:
        raise FileObservationError("unsupported_move_format")
    if sys.platform == "win32":
        from .windows_file_effects import observe_read_candidate
        return observe_read_candidate(path)
    return select_file(path)


@dataclass(slots=True)
class SelectedFileMove:
    source: SelectedFile = field(repr=False)
    destination: FolderIdentity = field(repr=False)
    previous: ChangeObservation | None = field(default=None, repr=False)
    name: str | None = field(default=None, repr=False)
    observed: ChangeObservation | None = field(default=None, init=False, repr=False)

    def __post_init__(self):
        if self.name is not None:
            _validate_name(self.name)
            if (Path(self.name).suffix.casefold() != self.source.path.suffix.casefold()
                    or self.source.path.name.casefold() == self.name.casefold()):
                raise FileObservationError("selected_rename_invalid")

    def prepare(self, *, restore, kind=ChangeKind.MOVE):
        if self.source.path.suffix.casefold() not in RELOCATION_SUFFIXES:
            raise FileObservationError("unsupported_move_format")
        if restore:
            if (self.name is not None or self.previous is None
                    or self.previous.change.kind not in (ChangeKind.MOVE, ChangeKind.QUARANTINE, ChangeKind.RENAME)
                    or self.previous.output.selection != self.source):
                raise FileObservationError("verified_move_required")
            return prepare_restore(self.previous, self.destination, byte_budget=FILE_MOVE_MAX_BYTES)
        if (self.previous is not None or kind not in (ChangeKind.MOVE, ChangeKind.QUARANTINE, ChangeKind.RENAME)
                or (kind is ChangeKind.RENAME) != (self.name is not None)):
            raise FileObservationError("fresh_selection_required")
        return prepare_relocation(self.source, self.destination, self.name or self.source.path.name,
                                  kind=kind, byte_budget=FILE_MOVE_MAX_BYTES)


def observe_folder(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise FileObservationError("absolute_selection_required")
    try:
        for parent in (*reversed(path.parents), path):
            info = _checked_stat(parent)
            if not stat.S_ISDIR(info.st_mode) or not info.st_ino:
                raise FileObservationError("folder_identity_unavailable")
        return FolderIdentity(path, info.st_dev, info.st_ino)
    except OSError as exc:
        raise FileObservationError("folder_unavailable") from exc


FOLDER_PREVIEW_MAX_ENTRIES = 64
FOLDER_PREVIEW_MAX_BYTES = 72 * 1024
FOLDER_SEARCH_MAX_FILE_BYTES = 128 * 1024
FOLDER_SEARCH_MAX_TOTAL_BYTES = FOLDER_PREVIEW_MAX_ENTRIES * TEXT_PREVIEW_MAX_BYTES
FOLDER_PDF_MAX_FILES = 4
FOLDER_PDF_MAX_BYTES = 2 * 1024 * 1024
FOLDER_WORD_MAX_FILES = 4
DOCUMENT_SEARCH_FORMATS = (".pdf", ".docx")


@dataclass(frozen=True, slots=True)
class TextMatch:
    first_line: int
    last_line: int
    digest: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class PdfMatch:
    page: int
    quote: str = field(repr=False)
    digest: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class WordMatch:
    location: str
    quote: str = field(repr=False)
    digest: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ListedFile:
    folder: FolderIdentity = field(repr=False)
    file: SelectedFile = field(repr=False)
    match: TextMatch | PdfMatch | WordMatch | None = field(default=None, repr=False)
    pdf_page_index: Callable[[bytes], tuple[str, ...]] | None = field(default=None, repr=False, compare=False)
    pdf_page_read: Callable[[bytes, int], str | None] | None = field(default=None, repr=False, compare=False)

    @property
    def label(self):
        return display_name(self.file.path.name)

    @property
    def inventory_label(self):
        if isinstance(self.match, PdfMatch):
            return f"{self.label} (sayfa {self.match.page})"
        return self.label

    @property
    def preview_supported(self):
        return self.file.path.suffix.lower() in TEXT_PREVIEW_SUFFIXES

    @property
    def preview_available(self):
        if isinstance(self.match, PdfMatch):
            return self.file.path.suffix.casefold() == '.pdf' and 0 < self.file.size <= FOLDER_PDF_MAX_BYTES
        if isinstance(self.match, WordMatch):
            return self.file.path.suffix.casefold() == ".docx" and 0 < self.file.size <= STRUCTURED_PREVIEW_MAX_BYTES
        limit = TEXT_PREVIEW_MAX_BYTES if self.match is None else FOLDER_SEARCH_MAX_FILE_BYTES
        return self.preview_supported and self.file.size <= limit


@dataclass(slots=True)
class FolderPreviewRead:
    """Only used while the typed folder Worker call is bound to its current request."""
    folder: FolderIdentity = field(repr=False)
    entries: tuple[ListedFile, ...] = field(default=(), init=False, repr=False)


def _listed_pdf_page_context(selection, raw, header):
    match = selection.match
    try:
        page = None
        if callable(selection.pdf_page_read):
            try:
                page = selection.pdf_page_read(raw, match.page)
            except DocumentIsolationUnavailable:
                raise
            except FileObservationError as exc:
                if str(exc) == "selection_changed":
                    raise
        if page is None:
            if not callable(selection.pdf_page_index):
                raise FileObservationError("selected_pdf_page_unavailable")
            pages = checked_pdf_index_pages(selection.pdf_page_index(raw))
            if not 1 <= match.page <= len(pages):
                raise FileObservationError("selected_pdf_page_unavailable")
            page = pages[match.page - 1]
        else:
            page = checked_pdf_index_pages((page,))[0]
        if local_search_key(match.quote) not in local_search_key(" ".join(page.split())):
            raise FileObservationError("selected_pdf_quote_unavailable")
        result = f"{header}\n\u00d6zg\u00fcn PDF sayfa metni (yaln\u0131z metin katman\u0131):\n{page}"
        if not valid_text_preview(result):
            raise FileObservationError("selected_match_preview_limit")
    except DocumentIsolationUnavailable:
        raise
    except FileObservationError as exc:
        if str(exc) == "selection_changed":
            raise
        result = f"{header}\n{match.quote}\nSayfa metni tam okunamad\u0131; yaln\u0131z arama al\u0131nt\u0131s\u0131 g\u00f6steriliyor."
    if _read_listed_pdf(selection) != raw:
        raise FileObservationError("selection_changed")
    return result


def read_document_preview(selection):
    if not isinstance(selection, ListedFile):
        return read_text_preview(selection)
    match = selection.match
    if match is None:
        return _read_listed_document(selection, byte_budget=TEXT_PREVIEW_MAX_BYTES)

    if isinstance(match, (PdfMatch, WordMatch)):
        if isinstance(match, WordMatch):
            raw = _read_listed_binary(selection, suffix=".docx", byte_budget=STRUCTURED_PREVIEW_MAX_BYTES)
            location = match.location
        else:
            raw = _read_listed_pdf(selection)
            location = f"sayfa {match.page}"
        if sha256(raw).hexdigest() != match.digest:
            raise FileObservationError("selection_changed")
        header = f"{selection.label} ({location})"
        if isinstance(match, PdfMatch) and (callable(selection.pdf_page_read) or callable(selection.pdf_page_index)):
            return _listed_pdf_page_context(selection, raw, header)
        result = f"{header}\n{match.quote}"
        if not valid_text_preview(result):
            raise FileObservationError("selected_match_preview_limit")
        return result
    text = _read_listed_document(selection, byte_budget=FOLDER_SEARCH_MAX_FILE_BYTES)
    if sha256(text.encode("utf-8")).hexdigest() != match.digest:
        raise FileObservationError("selection_changed")
    lines = text.splitlines()
    first, last = match.first_line, match.last_line
    if not 1 <= first <= last <= len(lines):
        raise FileObservationError("selected_match_unavailable")
    location = str(first) if first == last else f"{first}-{last}"
    result = f"{selection.label} (sat\u0131r {location})\n" + "\n".join(lines[first - 1:last])
    if not valid_text_preview(result):
        raise FileObservationError("selected_match_preview_limit")
    return result


def _read_listed_document(selection, *, byte_budget):
    if selection.file.path.parent != selection.folder.path:
        raise FileObservationError("listed_file_outside_folder")
    if sys.platform == "win32":
        from .windows_file_effects import read_listed_text
        return read_listed_text(selection, byte_budget=byte_budget)
    if observe_folder(selection.folder.path) != selection.folder:
        raise FileObservationError("selected_folder_changed")
    text = read_text_preview(selection.file, byte_budget=byte_budget)
    if observe_folder(selection.folder.path) != selection.folder:
        raise FileObservationError("selected_folder_changed")
    return text


def _read_listed_pdf(selection):
    return _read_listed_binary(selection, suffix=".pdf", byte_budget=FOLDER_PDF_MAX_BYTES)


def _read_listed_binary(selection, *, suffix, byte_budget):
    if selection.file.path.parent != selection.folder.path or selection.file.path.suffix.casefold() != suffix:
        raise FileObservationError("listed_file_outside_folder")
    if sys.platform == "win32":
        from .windows_file_effects import read_listed_bytes
        return read_listed_bytes(selection, byte_budget=byte_budget)
    if observe_folder(selection.folder.path) != selection.folder:
        raise FileObservationError("selected_folder_changed")
    raw = read_selected_bytes(selection.file, byte_budget=byte_budget)
    if observe_folder(selection.folder.path) != selection.folder:
        raise FileObservationError("selected_folder_changed")
    return raw


def select_folder_preview(path):
    if sys.platform == "win32":
        from .windows_file_effects import observe_inventory_folder
        return observe_inventory_folder(Path(path))
    return observe_folder(path)


def checked_folder_inventory(folder):
    if not isinstance(folder, FolderIdentity) or observe_folder(folder.path) != folder:
        raise FileObservationError("selected_folder_changed")
    files, rejected = inventory(folder.path, max_entries=FOLDER_PREVIEW_MAX_ENTRIES)
    if observe_folder(folder.path) != folder:
        raise FileObservationError("selected_folder_changed")
    return files, rejected


@dataclass(slots=True)
class FolderContentSearch:
    folder: FolderIdentity = field(repr=False)
    query: str = field(repr=False)
    suffix: str | tuple[str, str] | None = None
    modified_from: date | None = None
    modified_to: date | None = None
    pdf_search: Callable[[bytes, str | tuple[str, ...]], PdfTextMatches | tuple[int, PdfTextMatches]] | None = field(default=None, repr=False)
    alternative_phrases: tuple[str, ...] = field(default=(), repr=False)
    required_phrase: str = field(default="", repr=False)
    word_reader: LocalStructuredPreview | None = field(default=None, repr=False)
    pdf_index_read: Callable[[bytes], tuple[str, ...]] | None = field(default=None, repr=False)
    index_mode: str | None = None
    index_path: Path | None = field(default=None, init=False, repr=False)
    entries: tuple[ListedFile, ...] = field(default=(), init=False, repr=False)


def folder_search_filters(suffix=None, modified_from=None, modified_to=None):
    if suffix is not None and suffix not in (*TEXT_PREVIEW_SUFFIXES, *DOCUMENT_SEARCH_FORMATS, DOCUMENT_SEARCH_FORMATS):
        raise FileObservationError("invalid_search_file_type")

    def parse(value):
        if value is None:
            return None
        try:
            day = date.fromisoformat(value)
        except (TypeError, ValueError):
            raise FileObservationError("invalid_search_date") from None
        if value != day.isoformat():
            raise FileObservationError("invalid_search_date")
        return day

    start, end = parse(modified_from), parse(modified_to)
    if start is not None and end is not None and start > end:
        raise FileObservationError("invalid_search_date_range")
    return suffix, start, end


def select_folder_search(path, query, *, suffix=None, modified_from=None, modified_to=None,
                         pdf_search=None, alternative_phrases=(), word_reader=None, index_mode=None, pdf_index_read=None,
                         required_phrase=""):
    if (not isinstance(query, str) or not 1 <= len(query.strip()) <= 160
            or not query.isprintable()):
        raise FileObservationError("invalid_content_search")
    if index_mode not in (None, "use", "clear") or (index_mode == "use" and suffix not in (*DOCUMENT_SEARCH_FORMATS, DOCUMENT_SEARCH_FORMATS)):
        raise FileObservationError("invalid_document_index_mode")
    filters = folder_search_filters(suffix, modified_from, modified_to)
    formats = _folder_formats(suffix)
    if (type(alternative_phrases) is not tuple or len(alternative_phrases) > 2
            or (alternative_phrases and not any(kind in DOCUMENT_SEARCH_FORMATS for kind in formats))
            or any(type(term) is not str or not term.isprintable() or not 3 <= len(term.strip()) <= 100
                   for term in alternative_phrases)):
        raise FileObservationError("invalid_search_alternatives")
    if (type(required_phrase) is not str or (required_phrase and
            (suffix not in (*DOCUMENT_SEARCH_FORMATS, DOCUMENT_SEARCH_FORMATS)
             or alternative_phrases or index_mode == "use"
             or not 2 <= len(required_phrase.strip()) <= 160 or not required_phrase.isprintable()))):
        raise FileObservationError("invalid_required_document_phrase")
    key = local_search_key(query.strip())
    required_key = local_search_key(required_phrase.strip())
    if required_key:
        if required_key == key:
            raise FileObservationError("duplicate_required_document_phrase")
        if ".pdf" in formats and not callable(pdf_index_read):
            raise DocumentIsolationUnavailable("folder_pdf_index_unavailable")
    alternatives = tuple(local_search_key(term.strip()) for term in alternative_phrases)
    if len({key, *alternatives}) != 1 + len(alternatives):
        raise FileObservationError("invalid_search_alternatives")
    if ".pdf" in formats and not callable(pdf_search):
        raise DocumentIsolationUnavailable("folder_pdf_search_unavailable")
    if index_mode == "use" and ".pdf" in formats and not callable(pdf_index_read):
        raise DocumentIsolationUnavailable("folder_pdf_index_unavailable")
    if ".docx" in formats and not isinstance(word_reader, LocalStructuredPreview):
        raise DocumentIsolationUnavailable("folder_word_search_unavailable")
    return FolderContentSearch(select_folder_preview(path), key, *filters,
                               pdf_search=pdf_search if ".pdf" in formats else None,
                               alternative_phrases=alternatives, required_phrase=required_key,
                               word_reader=word_reader if ".docx" in formats else None, index_mode=index_mode,
                               pdf_index_read=pdf_index_read if ".pdf" in formats else None)


def _folder_formats(suffix):
    return DOCUMENT_SEARCH_FORMATS if suffix == DOCUMENT_SEARCH_FORMATS else (suffix,) if suffix else ()


def _selected_folder_inventory(folder):
    if sys.platform == "win32":
        from .windows_file_effects import read_folder_inventory
        return read_folder_inventory(folder)
    return checked_folder_inventory(folder)


def _first_search_span(text, query, *, wrapped):
    lines = text.splitlines()
    if not wrapped:
        return next(((number, number) for number, line in enumerate(lines, 1)
                     if query in local_search_key(line)), None)

    # Match literal text across adjacent non-empty lines of one plain-text
    # paragraph and map the normalized match back to its physical start line.
    query = " ".join(query.split())
    parts, origins, length = [], [], 0
    for number, line in enumerate([*lines, ""], 1):
        part = " ".join(local_search_key(line).split())
        if part:
            origins.append((length, number))
            parts.append(part)
            length += len(part) + 1
        elif parts:
            match = " ".join(parts).find(query)
            if match >= 0:
                last_char = match + len(query) - 1
                return (origins[bisect_right(origins, (match, number)) - 1][1],
                        origins[bisect_right(origins, (last_char, number)) - 1][1])
            parts.clear()
            origins.clear()
            length = 0
    return None


def _pdf_candidate_term(query):
    # Relax only a short, word-only phrase, never a number or exact notation.
    words = query.split()
    if 2 <= len(words) <= 5 and all(word.isalpha() for word in words):
        return next((word for word in words if 6 <= len(word) <= 32), None)
    return None


def checked_pdf_text_matches(result, query):
    if (type(result) is not PdfTextMatches or type(result.page_count) is not int
            or type(result.unsearched_pages) is not int or not 1 <= result.page_count <= 200
            or not 0 <= result.unsearched_pages <= result.page_count
            or type(result.more_matches) is not bool
            or type(result.matches) is not tuple or len(result.matches) > 12
            or len(result.matches) + result.unsearched_pages > result.page_count):
        raise FileObservationError("invalid_folder_pdf_result")
    page = 0
    for row in result.matches:
        if (type(row) is not SourceValue or row.kind != "text" or not row.location.startswith("page:")
                or not row.location[5:].isascii() or not row.location[5:].isdigit()
                or len(row.location[5:]) > 3 or not 1 <= len(row.text) <= 242
                or not row.text.isprintable() or query not in local_search_key(row.text)):
            raise FileObservationError("invalid_folder_pdf_result")
        current = int(row.location[5:])
        if not page < current <= result.page_count or row.location != f"page:{current}":
            raise FileObservationError("invalid_folder_pdf_result")
        page = current
    return result


def _contains_required_phrases(text, patterns):
    key = local_search_key(text)
    return all(pattern.search(key) for pattern in patterns)


def _find_pdf_lines_with_conditions(selection, patterns, read_pages):
    raw = _read_listed_pdf(selection)
    pages = checked_pdf_index_pages(read_pages(raw))
    digest = sha256(raw).hexdigest()
    matches = []
    seen = set()
    limited = False
    omitted_quotes = 0
    for number, page in enumerate(pages, 1):
        for line in page.splitlines():
            if not _contains_required_phrases(line, patterns):
                continue
            quote = line.strip()
            if not 1 <= len(quote) <= 242 or not quote.isprintable():
                omitted_quotes += 1
                continue
            key = (number, quote)
            if key in seen:
                continue
            if len(matches) == 12:
                limited = True
                break
            seen.add(key)
            matches.append(PdfMatch(number, quote, digest))
        if limited:
            break
    if _read_listed_pdf(selection) != raw:
        raise FileObservationError("selection_changed")
    return tuple(matches), limited, omitted_quotes


def _find_listed_pdf(selection, query, search, *, expected_digest=None, alternatives=(),
                     document_index=None, index_read=None):
    raw = _read_listed_pdf(selection)
    digest = sha256(raw).hexdigest()
    if expected_digest is not None and digest != expected_digest:
        raise FileObservationError("selection_changed")
    phrase = query
    incomplete = False
    if document_index is not None:
        name = selection.file.path.name
        phrases = (query, *alternatives)
        coverage = document_index.misses(name, digest, phrases)
        if coverage is None and index_read is not None and document_index.current(name, digest) is None:
            incomplete = document_index.known_partial(name, digest)
            if not incomplete:
                try:
                    pages = checked_pdf_index_pages(index_read(raw))
                except DocumentIsolationUnavailable:
                    raise
                except FileObservationError:
                    incomplete = True
                else:
                    if _read_listed_pdf(selection) != raw:
                        raise FileObservationError("selection_changed")
                    document_index.remember(name, digest, tuple(local_search_key(" ".join(part.strip() for part in page.splitlines()))
                                                                         for page in pages),
                                            coverage=len(pages))
                    coverage = document_index.misses(name, digest, phrases)
            document_index.incomplete += int(incomplete)
        if coverage is not None:
            if _read_listed_pdf(selection) != raw:
                raise FileObservationError("selection_changed")
            return (), 0, coverage, digest, phrase, False
    if alternatives:
        phrases = (query, *alternatives)
        response = search(raw, phrases)
        if (type(response) is not tuple or len(response) != 2 or type(response[0]) is not int
                or not 0 <= response[0] < len(phrases)):
            raise FileObservationError("invalid_folder_pdf_result")
        index, value = response
        phrase = phrases[index]
    else:
        value = search(raw, query)
    result = checked_pdf_text_matches(value, phrase)
    if _read_listed_pdf(selection) != raw:
        raise FileObservationError("selection_changed")
    if incomplete:
        # A partial receipt never excludes a file. Skip only a redundant
        # attempt to build its full index, not the live search.
        if result.unsearched_pages:
            if not document_index.known_partial(name, digest):
                document_index.remember(name, digest, (), coverage=0)
        else:
            document_index.forget(name)
    rows = result.matches
    if expected_digest is not None:
        term = re.compile(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)")
        rows = tuple(row for row in rows if term.search(local_search_key(row.text)))
    matches = tuple(PdfMatch(int(row.location[5:]), row.text, digest) for row in rows)
    return matches, result.unsearched_pages, result.page_count, digest, phrase, result.more_matches


def _find_listed_word(selection, phrases, reader, *, index=None, required_patterns=()):
    if not isinstance(reader, LocalStructuredPreview):
        raise DocumentIsolationUnavailable("folder_word_search_unavailable")
    raw = _read_listed_binary(selection, suffix=".docx", byte_budget=STRUCTURED_PREVIEW_MAX_BYTES)
    digest = sha256(raw).hexdigest()
    if index is not None and index.misses(selection.file.path.name, digest, phrases):
        if _read_listed_binary(selection, suffix=".docx", byte_budget=STRUCTURED_PREVIEW_MAX_BYTES) != raw:
            raise FileObservationError("selection_changed")
        return None, None
    selected = reader.select(selection.file.path)
    if selected.source != selection.file:
        raise FileObservationError("selection_changed")
    observed = selected.observe()
    if (sha256(raw).hexdigest() != observed.digest
            or _read_listed_binary(selection, suffix=".docx", byte_budget=STRUCTURED_PREVIEW_MAX_BYTES) != raw):
        raise FileObservationError("selection_changed")
    if index is not None:
        index.remember(selection.file.path.name, digest, tuple(local_search_key(row.text)
                       for row in observed.values if word_preview_location(row) is not None))
    for row in observed.values:
        location = word_preview_location(row)
        if location is None:
            continue
        if required_patterns:
            if _contains_required_phrases(row.text, required_patterns):
                return WordMatch(location, row.text, observed.digest), phrases[0]
            continue
        key = local_search_key(row.text)
        if (phrase := next((value for value in phrases if value in key), None)) is not None:
            return WordMatch(location, row.text, observed.digest), phrase
    return None, None


def word_preview_location(row):
    if row.kind != "text":
        return None
    found = re.fullmatch(r"body:block:([1-9][0-9]{0,7}):(?:text|paragraph|row:([1-9][0-9]{0,7}):column:([1-9][0-9]{0,7}))",
                         row.location)
    if found is None:
        return None
    block, row_number, column = found.groups()
    section = f"bölüm {block}"
    return section if row_number is None else f"{section}, tablo satır {row_number}, sütun {column}"


def read_folder_search(request):
    """Search bounded first-level text files or an explicit isolated document format."""
    if not isinstance(request, FolderContentSearch):
        raise FileObservationError("folder_selection_required")
    if request.index_mode is not None:
        from .document_index import DocumentFolderIndex
        import sqlite3
        if request.index_path is None:
            raise FileObservationError("document_index_profile_unavailable")
        try:
            with DocumentFolderIndex(request.index_path, request.folder,
                                     ".pdf+.docx" if request.suffix == DOCUMENT_SEARCH_FORMATS else
                                     ".pdf" if request.suffix == ".pdf" else ".docx") as index:
                if request.index_mode == "clear":
                    index.clear()
                    return _read_folder_search(request, index_cleared=True)
                return _read_folder_search(request, index=index)
        except sqlite3.Error as exc:
            raise FileObservationError("document_index_unavailable") from exc
    return _read_folder_search(request)


def _read_folder_search(request, *, index=None, index_cleared=False):
    request.entries = ()
    files, rejected = _selected_folder_inventory(request.folder)
    rows, entries = [], []
    skipped, read, filtered = len(rejected), 0, 0
    remaining = FOLDER_SEARCH_MAX_TOTAL_BYTES
    formats = _folder_formats(request.suffix)
    pdf_mode = ".pdf" in formats
    word_mode = ".docx" in formats
    word_attempted = 0
    word_phrases = (request.query, *request.alternative_phrases) if word_mode else ()
    required_patterns = (tuple(re.compile(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)")
                               for phrase in (request.query, request.required_phrase))
                         if request.required_phrase else ())
    if pdf_mode and not callable(request.pdf_search):
        raise DocumentIsolationUnavailable("folder_pdf_search_unavailable")
    if word_mode and not isinstance(request.word_reader, LocalStructuredPreview):
        raise DocumentIsolationUnavailable("folder_word_search_unavailable")
    pdf_attempted = unread_pages = pdf_size_skips = pdf_count_skips = 0
    candidate_term = (_pdf_candidate_term(request.query) if request.suffix == ".pdf"
                      and not request.alternative_phrases and not request.required_phrase else None)
    candidate_files = []
    pdf_limited = False
    omitted_pdf_quotes = 0
    for file in files:
        suffix = file.path.suffix.casefold()
        if formats and suffix not in formats:
            filtered += 1
            continue
        if request.modified_from is not None or request.modified_to is not None:
            try:
                day = datetime.fromtimestamp(file.modified_ns // 1_000_000_000).date()
            except (OverflowError, OSError, ValueError):
                skipped += 1
                continue
            if ((request.modified_from is not None and day < request.modified_from)
                    or (request.modified_to is not None and day > request.modified_to)):
                filtered += 1
                continue
        selection = ListedFile(request.folder, file)
        if pdf_mode and suffix == ".pdf":
            if not 0 < file.size <= FOLDER_PDF_MAX_BYTES:
                skipped += 1
                if file.size > FOLDER_PDF_MAX_BYTES:
                    pdf_size_skips += 1
                continue
            if pdf_attempted >= FOLDER_PDF_MAX_FILES:
                skipped += 1
                pdf_count_skips += 1
                continue
            pdf_attempted += 1
            try:
                if required_patterns:
                    matches, more_matches, omitted = _find_pdf_lines_with_conditions(
                        selection, required_patterns, request.pdf_index_read)
                    omitted_pdf_quotes += omitted
                    unsearched = 0
                else:
                    matches, unsearched, pages, digest, matched_phrase, more_matches = _find_listed_pdf(
                        selection, request.query, request.pdf_search, alternatives=request.alternative_phrases,
                        document_index=index, index_read=request.pdf_index_read)
            except DocumentIsolationUnavailable:
                raise
            except FileObservationError as exc:
                if str(exc) == "selected_folder_changed":
                    raise
                if index is not None:
                    index.forget(file.path.name)
                skipped += 1
                continue
            read += 1
            unread_pages += unsearched
            pdf_limited |= more_matches
            if matches:
                for match in matches:
                    entry = ListedFile(request.folder, file, match)
                    entries.append(entry)
                    row = entry.inventory_label
                    if required_patterns:
                        row = f'{row} | "{match.quote}"'
                    if request.alternative_phrases:
                        row = f'Aday: {row} | Eşleşen ifade: "{matched_phrase}"'
                    rows.append(row)
            elif candidate_term is not None and unsearched < pages:
                candidate_files.append((selection, digest))
            continue
        if word_mode and suffix == ".docx":
            if not 0 < file.size <= STRUCTURED_PREVIEW_MAX_BYTES or word_attempted >= FOLDER_WORD_MAX_FILES:
                skipped += 1
                continue
            word_attempted += 1
            try:
                match, matched_phrase = _find_listed_word(selection, word_phrases, request.word_reader, index=index,
                                                          required_patterns=required_patterns)
            except DocumentIsolationUnavailable:
                raise
            except FileObservationError as exc:
                if str(exc) == "selected_folder_changed":
                    raise
                if index is not None:
                    index.forget(selection.file.path.name)
                skipped += 1
                continue
            read += 1
            if match is not None:
                entries.append(ListedFile(request.folder, file, match))
                row = f"{selection.label} ({match.location})"
                if request.alternative_phrases:
                    row = f'Aday: {row} | Eşleşen ifade: "{matched_phrase}"'
                rows.append(row)
            continue
        if not selection.preview_supported or file.size > min(remaining, FOLDER_SEARCH_MAX_FILE_BYTES):
            skipped += 1
            continue
        remaining -= file.size
        try:
            text = _read_listed_document(selection, byte_budget=FOLDER_SEARCH_MAX_FILE_BYTES)
        except FileObservationError as exc:
            if str(exc) == "selected_folder_changed":
                raise
            skipped += 1
            continue
        read += 1
        span = _first_search_span(text, request.query, wrapped=file.path.suffix.casefold() == ".txt")
        if span is not None:
            # A search row is a reference to its evidence, not a full preview.
            match = TextMatch(*span, sha256(text.encode("utf-8")).hexdigest())
            selection = ListedFile(request.folder, file, match)
            entries.append(selection)
            rows.append(f"{selection.label} (satır {span[0]})")
    exact_count, candidate_skipped = len({entry.file.path for entry in entries}), 0
    if not exact_count and candidate_term and candidate_files:
        for selection, digest in candidate_files:
            try:
                matches, _, _, _, _, more_matches = _find_listed_pdf(
                    selection, candidate_term, request.pdf_search, expected_digest=digest, document_index=index)
            except DocumentIsolationUnavailable:
                raise
            except FileObservationError as exc:
                if str(exc) == "selected_folder_changed":
                    raise
                candidate_skipped += 1
                continue
            pdf_limited |= more_matches
            for match in matches:
                entry = ListedFile(request.folder, selection.file, match)
                entries.append(entry)
                rows.append(f"Aday: {entry.inventory_label}")
    if select_folder_preview(request.folder.path) != request.folder:
        raise FileObservationError("selected_folder_changed")
    hit_label = "aday dosya" if request.alternative_phrases else "eşleşen dosya"
    if omitted_pdf_quotes and not request.alternative_phrases:
        hit_label = "alıntısı gösterilen eşleşen dosya"
    summary = f"{exact_count} {hit_label}, {read} okunan dosya, {skipped} atlanan öğe."
    if request.alternative_phrases:
        summary += " Seçili ifadeler birlikte arandı. Adaylar kaynak alıntısıyla gösterilir; hiçbir dosya seçilmedi."
    if request.suffix is not None or request.modified_from is not None or request.modified_to is not None:
        summary += f" {filtered} filtre dışı."
    if request.required_phrase:
        scope = ("PDF metin sat\u0131r\u0131 veya Word paragraf\u0131/h\u00fccresi" if pdf_mode and word_mode else
                 "PDF metin sat\u0131r\u0131" if pdf_mode else "Word paragraf\u0131/h\u00fccresi")
        summary += f" Her iki ifade ayn\u0131 {scope} i\u00e7inde arand\u0131; tek ifadeye d\u00fc\u015f\u00fclmedi."
    if pdf_mode:
        summary += " Yalnız PDF metin katmanı arandı; OCR yapılmadı."
        limits = []
        if pdf_size_skips:
            limits.append(f"{pdf_size_skips} PDF boyut sınırı ({FOLDER_PDF_MAX_BYTES // (1024 * 1024)} MiB)")
        if pdf_count_skips:
            limits.append(f"{pdf_count_skips} PDF dosya sınırı ({FOLDER_PDF_MAX_FILES})")
        if limits:
            summary += " Atlanma nedeni: " + ", ".join(limits) + "."
    if word_mode:
        summary += (" Word önizlemesindeki paragraflar ve tablo hücreleri arandı; belgenin devamı dahil değil."
                    f" Sınır: {FOLDER_WORD_MAX_FILES} dosya, dosya başına {STRUCTURED_PREVIEW_MAX_BYTES // 1024} KiB.")
    if index_cleared:
        summary += " İndeks temizlendi."
    if index is not None:
        if pdf_mode:
            label = "Word/PDF" if word_mode else "PDF"
            source = "belgeden" if word_mode else "sayfadan"
            summary += f" Yerel {label} indeksi: {index.eliminated} arama geçişi gereksiz kaldı; eşleşmeler özgün {source} yeniden doğrulandı."
            if index.incomplete:
                summary += f" {index.incomplete} PDF tam indekslenemedi; normal arama uygulandı."
        else:
            summary += f" Yerel Word indeksi: {index.eliminated} indeks adayı elendi; eşleşmeler özgün belgeden yeniden doğrulandı."
    if pdf_limited:
        summary += " PDF sonuç sınırına ulaşıldı; daha dar bir ifadeyle tekrar arayabilirsiniz."
    if omitted_pdf_quotes:
        summary += f" {omitted_pdf_quotes} PDF eşleşmesi alıntı sınırı nedeniyle gösterilmedi."
    if unread_pages:
        summary += f" {unread_pages} okunamayan PDF sayfası."
    if skipped or unread_pages:
        summary += " Tarama eksik; atlanan öğeler için sonuç bilinmiyor."
    if rows and not exact_count:
        summary += f' Tam ifade bulunamad\u0131; yaln\u0131z "{candidate_term}" kelimesini i\u00e7eren adaylar:'
    if candidate_skipped:
        summary += f" Aday aramas\u0131nda {candidate_skipped} dosya do\u011frulanamad\u0131."
    result = "\n".join((summary, *rows))
    if not valid_folder_preview(result):
        raise FileObservationError("inventory_display_limit_exceeded")
    request.entries = tuple(entries)
    return result


def read_folder_preview(request):
    if not isinstance(request, FolderPreviewRead):
        raise FileObservationError("folder_selection_required")
    folder = request.folder
    files, rejected = _selected_folder_inventory(folder)
    rows = [f"{len(files)} dosya, {len(rejected)} atlanan öğe."]
    for file in files:
        # Display one unambiguous row per file; do not interpret control characters.
        name = display_name(file.path.name)
        rows.append(f"{name} ({file.size} bayt)")
    text = "\n".join(rows)
    if not valid_folder_preview(text):
        raise FileObservationError("inventory_display_limit_exceeded")
    request.entries = tuple(ListedFile(folder, file) for file in files)
    return text


def valid_folder_preview(text):
    return (type(text) is str and len(text.encode("utf-8")) <= FOLDER_PREVIEW_MAX_BYTES
            and 1 <= len(text.splitlines()) <= FOLDER_PREVIEW_MAX_ENTRIES + 1
            and all(ch.isprintable() or ch == "\n" for ch in text))


def _validate_name(name):
    # One Windows-compatible leaf only, no stream, device, traversal or
    # trailing normalization. The native adapter must still validate handles.
    if (not isinstance(name, str) or not name or name in (".", "..")
            or name[-1] in " ." or any(ord(c) < 32 or c in '<>:"/\\|?*' for c in name)):
        raise FileObservationError("invalid_destination_name")
    stem = name.split(".", 1)[0].rstrip(" ").upper()
    reserved = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    reserved.update(prefix + digit for prefix in ("COM", "LPT") for digit in "123456789¹²³")
    if stem in reserved:
        raise FileObservationError("invalid_destination_name")


def _absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    except OSError as exc:
        raise FileObservationError("destination_unavailable") from exc
    return False


def _check_destination(folder, name):
    if not isinstance(folder, FolderIdentity) or observe_folder(folder.path) != folder:
        raise FileObservationError("destination_folder_changed")
    _validate_name(name)
    # Also reject case-only collisions on case-sensitive test volumes.
    try:
        if any(child.name.casefold() == name.casefold() for child in folder.path.iterdir()):
            raise FileObservationError("destination_exists")
    except OSError as exc:
        raise FileObservationError("destination_unavailable") from exc
    if not _absent(folder.path / name):
        raise FileObservationError("destination_exists")


def content_identity(selection, *, byte_budget):
    raw = read_selected_bytes(selection, byte_budget=byte_budget)
    return ContentIdentity(selection, sha256(raw).hexdigest())


def prepare_create(folder, name, data, *, byte_budget):
    if type(byte_budget) is not int or byte_budget < 0 or not isinstance(data, bytes):
        raise FileObservationError("invalid_create_payload")
    if len(data) > byte_budget:
        raise FileObservationError("budget_exceeded")
    _check_destination(folder, name)
    return ChangeInput(ChangeKind.CREATE, None, folder, name, sha256(data).hexdigest(), len(data))


def prepare_relocation(source, folder, name, *, kind, byte_budget):
    if not isinstance(kind, ChangeKind) or kind not in (
            ChangeKind.MOVE, ChangeKind.RENAME, ChangeKind.QUARANTINE):
        raise FileObservationError("invalid_relocation_kind")
    _check_destination(folder, name)
    if not isinstance(source, SelectedFile):
        raise FileObservationError("selection_required")
    if source.device != folder.device:
        raise FileObservationError("cross_volume_move_not_supported")
    if kind is ChangeKind.RENAME and source.path.parent != folder.path:
        raise FileObservationError("rename_requires_same_folder")
    source_folder = observe_folder(source.path.parent)
    observed = content_identity(source, byte_budget=byte_budget)
    return ChangeInput(kind, observed, folder, name, observed.digest, source.size, source_folder)


def _validate_change_shape(change):
    if (not isinstance(change, ChangeInput) or not isinstance(change.kind, ChangeKind)
            or not isinstance(change.destination, FolderIdentity)
            or type(change.size) is not int or change.size < 0
            or not isinstance(change.digest, str) or len(change.digest) != 64
            or any(c not in "0123456789abcdef" for c in change.digest)):
        raise FileObservationError("invalid_typed_change")
    _validate_name(change.name)
    if change.kind is ChangeKind.CREATE:
        if change.source is not None or change.source_folder is not None:
            raise FileObservationError("invalid_typed_change")
        return
    if (not isinstance(change.source, ContentIdentity)
            or not isinstance(change.source.selection, SelectedFile)
            or not isinstance(change.source_folder, FolderIdentity)):
        raise FileObservationError("invalid_typed_change")
    old = change.source.selection
    if (old.path.parent != change.source_folder.path
            or old.device != change.source_folder.device
            or old.device != change.destination.device
            or change.digest != change.source.digest or change.size != old.size
            or old.path == change.output_path):
        raise FileObservationError("relocation_identity_mismatch")
    if change.kind is ChangeKind.RENAME and change.source_folder != change.destination:
        raise FileObservationError("rename_requires_same_folder")


def validate_before_change(change, *, byte_budget, data=None):
    """Revalidate intent inputs; the adapter must still fence the native call."""
    _validate_change_shape(change)
    _check_destination(change.destination, change.name)
    if change.kind is ChangeKind.CREATE:
        if (change.source is not None or change.source_folder is not None or not isinstance(data, bytes)
                or len(data) != change.size or sha256(data).hexdigest() != change.digest):
            raise FileObservationError("create_payload_changed")
        if type(byte_budget) is not int or byte_budget < len(data):
            raise FileObservationError("budget_exceeded")
    else:
        if (change.source is None or change.source_folder is None or data is not None
                or change.source_folder.path != change.source.selection.path.parent
                or observe_folder(change.source_folder.path) != change.source_folder):
            raise FileObservationError("relocation_source_required")
        if content_identity(change.source.selection, byte_budget=byte_budget) != change.source:
            raise FileObservationError("source_content_changed")
        if (change.source.selection.device != change.destination.device
                or change.size != change.source.selection.size
                or change.digest != change.source.digest):
            raise FileObservationError("relocation_identity_mismatch")


def observe_after_change(change, *, byte_budget):
    """Check actual output, not proof that this attempt caused the change."""
    _validate_change_shape(change)
    if observe_folder(change.destination.path) != change.destination:
        raise FileObservationError("destination_folder_changed")
    output = content_identity(select_file(change.output_path), byte_budget=byte_budget)
    if output.digest != change.digest or output.selection.size != change.size:
        raise FileObservationError("output_content_mismatch")
    if change.source is not None:
        if (change.source_folder is None or
                observe_folder(change.source_folder.path) != change.source_folder):
            raise FileObservationError("source_folder_changed")
        old = change.source.selection
        if (output.selection.device, output.selection.inode) != (old.device, old.inode):
            raise FileObservationError("output_identity_mismatch")
        if not _absent(old.path):
            raise FileObservationError("source_still_exists")
    return ChangeObservation(change, output)


def prepare_restore(accepted, original_folder, *, byte_budget):
    """Requires a Core-accepted receipt at integration, not a model claim.

    This domain function alone cannot determine whether a receipt was accepted.
    """
    if (not isinstance(accepted, ChangeObservation) or accepted.change.source is None
            or accepted.change.kind not in (ChangeKind.MOVE, ChangeKind.RENAME, ChangeKind.QUARANTINE)):
        raise FileObservationError("relocation_observation_required")
    _validate_change_shape(accepted.change)
    original = accepted.change.source.selection.path
    if (not isinstance(original_folder, FolderIdentity)
            or original_folder.path != original.parent
            or original_folder != accepted.change.source_folder):
        raise FileObservationError("original_folder_mismatch")
    _check_destination(original_folder, original.name)
    if observe_after_change(accepted.change, byte_budget=byte_budget) != accepted:
        raise FileObservationError("restore_source_changed")
    return ChangeInput(ChangeKind.RESTORE, accepted.output, original_folder,
                       original.name, accepted.output.digest, accepted.output.selection.size,
                       accepted.change.destination)
