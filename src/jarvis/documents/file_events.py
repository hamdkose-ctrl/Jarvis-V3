"""15.5: reconciliation of an observed folder after an OS notification.

No timer, background thread, queue, goal or independent watcher. The future
single Windows notification adapter supplies the signal; only the canonical
Scheduler may turn an accepted observation into a task (stage 17).
"""
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from hashlib import sha256

from jarvis.file_changes import (FOLDER_PREVIEW_MAX_ENTRIES,
                           valid_folder_preview)
from jarvis.file_identity import FileObservationError, FolderIdentity, SelectedFile, observe_folder
from jarvis.file_documents import display_name, inventory, read_selected_bytes


@dataclass(frozen=True, slots=True)
class FolderSnapshot:
    folder: FolderIdentity
    files: tuple[SelectedFile, ...]
    rejected: tuple[tuple[str, str], ...]


class ChangeType(StrEnum):
    ADDED = "added"
    REMOVED = "removed"
    MODIFIED = "modified"
    REPLACED = "replaced"
    RECOVERED = "recovered"  # first reliable observation after an unresolved entry


@dataclass(frozen=True, slots=True)
class FileDelta:
    kind: ChangeType
    before: SelectedFile | None
    after: SelectedFile | None


@dataclass(frozen=True, slots=True)
class FolderDelta:
    changes: tuple[FileDelta, ...]
    unresolved_names: tuple[str, ...]


def snapshot(folder, *, max_entries=FOLDER_PREVIEW_MAX_ENTRIES):
    if type(max_entries) is not int or not 1 <= max_entries <= FOLDER_PREVIEW_MAX_ENTRIES:
        raise FileObservationError("invalid_inventory_limit")
    if not isinstance(folder, FolderIdentity) or observe_folder(folder.path) != folder:
        raise FileObservationError("watched_folder_changed")
    files, rejected = inventory(folder.path, max_entries=max_entries)
    if observe_folder(folder.path) != folder:
        raise FileObservationError("watched_folder_changed")
    return FolderSnapshot(folder, files, rejected)


def reconcile(previous, current):
    """Observe differences, never invent event history or infer a rename."""
    if (not isinstance(previous, FolderSnapshot) or not isinstance(current, FolderSnapshot)
            or previous.folder != current.folder):
        raise FileObservationError("watched_folder_changed")
    old = {entry.path.name: entry for entry in previous.files}
    new = {entry.path.name: entry for entry in current.files}
    previously_unresolved = {name for name, _ in previous.rejected}
    currently_unresolved = {name for name, _ in current.rejected}
    # If an unreadable entry disappeared, report unknown history rather than
    # manufacture a removal. A recovered regular file has a fresh observation.
    unresolved = currently_unresolved | (previously_unresolved - new.keys())
    changes = []
    for name in sorted(old.keys() | new.keys(), key=lambda item: (item.casefold(), item)):
        if name in unresolved:
            continue
        before, after = old.get(name), new.get(name)
        if name in previously_unresolved:
            kind = ChangeType.RECOVERED
        elif before is None:
            kind = ChangeType.ADDED
        elif after is None:
            kind = ChangeType.REMOVED
        elif (before.device, before.inode) != (after.device, after.inode):
            kind = ChangeType.REPLACED
        elif before != after:
            kind = ChangeType.MODIFIED
        else:
            continue
        changes.append(FileDelta(kind, before, after))
    return FolderDelta(tuple(changes), tuple(sorted(unresolved)))


WATCH_TIMEOUT_MS = 8000
_WATCH_HASH_LIMIT = 1024 * 1024


@dataclass(frozen=True, slots=True)
class FolderWatchRead:
    folder: FolderIdentity = field(repr=False)
    cancelled: Callable[[], bool] = field(repr=False)


def read_folder_watch(request):
    """One explicit Windows observation, not a background job or event history."""
    from jarvis.windows.windows_file_notification import DirectorySignal, WindowsDirectoryNotification

    if not isinstance(request, FolderWatchRead) or request.cancelled():
        raise FileObservationError("watch_selection_required")
    with WindowsDirectoryNotification(request.folder) as source:
        before = snapshot(request.folder)
        signal = source.wait(WATCH_TIMEOUT_MS, cancelled=request.cancelled)
        if request.cancelled():
            raise FileObservationError("watch_cancelled")
        if signal is DirectorySignal.TIMEOUT:
            return "Windows: bekleme süresinde klasör bildirimi alınmadı."
        delta = reconcile(before, snapshot(request.folder))
        text = _watch_preview(delta, request.cancelled)
    if request.cancelled() or not valid_folder_preview(text):
        raise FileObservationError("watch_result_unavailable")
    return text


def _watch_preview(delta, cancelled):
    labels = {ChangeType.ADDED: "Yeni", ChangeType.REMOVED: "Kaldırıldı",
              ChangeType.MODIFIED: "Güncellendi", ChangeType.REPLACED: "Yerine başka dosya geldi",
              ChangeType.RECOVERED: "Yeniden okunabilir"}
    lines = [f"Windows: {len(delta.changes)} değişiklik, {len(delta.unresolved_names)} doğrulanamayan öğe."]
    if len(delta.changes) > FOLDER_PREVIEW_MAX_ENTRIES:
        raise FileObservationError("watch_result_limit_exceeded")
    budget = _WATCH_HASH_LIMIT
    for item in delta.changes:
        if cancelled():
            raise FileObservationError("watch_cancelled")
        file = item.after if item.after is not None else item.before
        if item.after is None:
            proof = "önceki kimlik ve boyut; içerik artık yok"
        elif file.size > budget:
            proof = "içerik özeti boyut sınırı nedeniyle alınmadı"
        else:
            budget -= file.size
            try:
                digest = sha256(read_selected_bytes(file, byte_budget=file.size)).hexdigest()
                proof = f"SHA-256 {digest}"
            except (OSError, ValueError):
                # A changing file is not a verified current output.
                lines.append(f"{display_name(file.path.name)}: dosya değişti veya okunamadı; yeniden doğrulanamadı.")
                continue
        lines.append(f"{labels[item.kind]}: {display_name(file.path.name)} "
                     f"(kimlik {file.device}:{file.inode}, {file.size} bayt; {proof})")
    return "\n".join(lines)
