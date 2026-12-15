"""Stage 15 domain preparation: selected local inputs and source-bearing reads.

Not a runtime entry point or permission authority. The future Core-bound worker
must supply trusted selections, a live lease and a resource budget. These
portable checks are not a Windows handle-relative confinement guarantee.
"""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import csv
import io
import os
import stat
import sys


class FileObservationError(ValueError):
    """A selected file could not be observed reliably."""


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


def inventory(folder):
    """Observe immediate regular children; report rejected entries separately."""
    root = Path(folder)
    if not root.is_absolute() or ".." in root.parts:
        raise FileObservationError("absolute_selection_required")
    try:
        for parent in (*reversed(root.parents), root):
            if not stat.S_ISDIR(_checked_stat(parent).st_mode):
                raise FileObservationError("invalid_folder")
        before = _checked_stat(root)
        files, rejected = [], []
        for child in sorted(root.iterdir(), key=lambda item: (item.name.casefold(), item.name)):
            try:
                info = _checked_stat(child)
                if stat.S_ISREG(info.st_mode):
                    files.append(select_file(child))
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
        if _observe(selection.path) != selection:
            raise FileObservationError("selection_changed")
        if sys.platform == "win32":
            # Same native handle traversal and identity check as file effects.
            # Import lazily: the native adapter also uses these domain types.
            from .windows_file_effects import read_candidate
            return read_candidate(selection)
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


def read_document(selection, *, byte_budget, structured_limits=None):
    """Read exactly the selected version within a caller-supplied byte budget."""
    if not isinstance(selection, SelectedFile):
        raise FileObservationError("selection_required")
    if type(byte_budget) is not int or byte_budget < 0:
        raise FileObservationError("invalid_budget")
    if selection.size > byte_budget:
        raise FileObservationError("budget_exceeded")
    suffix = selection.path.suffix.casefold()
    structured = suffix in (".pdf", ".docx", ".xlsx") and structured_limits is not None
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
            rows = csv.reader(io.StringIO(text, newline=""), strict=True)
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
