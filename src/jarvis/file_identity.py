"""Identity of selected local files and folders, and their path checks."""

from dataclasses import dataclass
from pathlib import Path
import stat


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


@dataclass(frozen=True, slots=True)
class FolderIdentity:
    path: Path
    device: int
    inode: int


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
