"""15.4/15.5: typed file effect inputs and evidence preparation.

These functions do not perform changes, grant permission or commit success.
The Core-bound Windows adapter must hold verified handles and a live lease,
record intent before the physical call, and validate the actual result.
"""
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
from enum import StrEnum
from unicodedata import normalize
import stat
import sys

from .file_documents import (FileObservationError, SelectedFile, TEXT_PREVIEW_MAX_BYTES, TEXT_PREVIEW_SUFFIXES, _checked_stat,
                             inventory, read_selected_bytes, read_text_preview, select_file, valid_text_preview)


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


@dataclass(frozen=True, slots=True)
class TextMatch:
    first_line: int
    last_line: int
    digest: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ListedFile:
    folder: FolderIdentity = field(repr=False)
    file: SelectedFile = field(repr=False)
    match: TextMatch | None = field(default=None, repr=False)

    @property
    def label(self):
        return display_name(self.file.path.name)

    @property
    def preview_supported(self):
        return self.file.path.suffix.lower() in TEXT_PREVIEW_SUFFIXES

    @property
    def preview_available(self):
        limit = TEXT_PREVIEW_MAX_BYTES if self.match is None else FOLDER_SEARCH_MAX_FILE_BYTES
        return self.preview_supported and self.file.size <= limit


@dataclass(slots=True)
class FolderPreviewRead:
    """Only used while the typed folder Worker call is bound to its current request."""
    folder: FolderIdentity = field(repr=False)
    entries: tuple[ListedFile, ...] = field(default=(), init=False, repr=False)


def display_name(name):
    return "".join(ch if ch.isprintable() else f"\\u{ord(ch):04x}" for ch in name)


def read_document_preview(selection):
    if not isinstance(selection, ListedFile):
        return read_text_preview(selection)
    match = selection.match
    if match is None:
        return _read_listed_document(selection, byte_budget=TEXT_PREVIEW_MAX_BYTES)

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


def local_search_key(value):
    return normalize("NFC", value).casefold().replace("i\u0307", "i").replace("\u0131", "i")


@dataclass(slots=True)
class FolderContentSearch:
    folder: FolderIdentity = field(repr=False)
    query: str = field(repr=False)
    suffix: str | None = None
    modified_from: date | None = None
    modified_to: date | None = None
    entries: tuple[ListedFile, ...] = field(default=(), init=False, repr=False)


def folder_search_filters(suffix=None, modified_from=None, modified_to=None):
    if suffix is not None and (not isinstance(suffix, str) or suffix not in TEXT_PREVIEW_SUFFIXES):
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


def select_folder_search(path, query, *, suffix=None, modified_from=None, modified_to=None):
    if (not isinstance(query, str) or not 1 <= len(query.strip()) <= 160
            or not query.isprintable()):
        raise FileObservationError("invalid_content_search")
    filters = folder_search_filters(suffix, modified_from, modified_to)
    return FolderContentSearch(select_folder_preview(path), local_search_key(query.strip()), *filters)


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


def read_folder_search(request):
    """Search bounded first-level UTF-8 files; report names and first line numbers."""
    if not isinstance(request, FolderContentSearch):
        raise FileObservationError("folder_selection_required")
    request.entries = ()
    files, rejected = _selected_folder_inventory(request.folder)
    rows, entries = [], []
    skipped, read, filtered = len(rejected), 0, 0
    remaining = FOLDER_SEARCH_MAX_TOTAL_BYTES
    for file in files:
        if request.suffix is not None and file.path.suffix.casefold() != request.suffix:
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
            # Small hits use the existing full preview; large hits expose only verified matching lines.
            if file.size > TEXT_PREVIEW_MAX_BYTES:
                match = TextMatch(*span, sha256(text.encode("utf-8")).hexdigest())
                selection = ListedFile(request.folder, file, match)
            entries.append(selection)
            rows.append(f"{selection.label} (satır {span[0]})")
    if select_folder_preview(request.folder.path) != request.folder:
        raise FileObservationError("selected_folder_changed")
    summary = f"{len(rows)} eşleşen dosya, {read} okunan dosya, {skipped} atlanan öğe."
    if request.suffix is not None or request.modified_from is not None or request.modified_to is not None:
        summary += f" {filtered} filtre dışı."
    if skipped:
        summary += " Tarama eksik; atlanan öğeler için sonuç bilinmiyor."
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
