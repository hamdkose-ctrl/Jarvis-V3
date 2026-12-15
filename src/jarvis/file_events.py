"""15.5: reconciliation of an observed folder after an OS notification.

No timer, background thread, queue, goal or independent watcher. The future
single Windows notification adapter supplies the signal; only the canonical
Scheduler may turn an accepted observation into a task (stage 17).
"""
from dataclasses import dataclass
from enum import StrEnum

from .file_changes import FolderIdentity, observe_folder
from .file_documents import FileObservationError, SelectedFile, inventory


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


def snapshot(folder):
    if not isinstance(folder, FolderIdentity) or observe_folder(folder.path) != folder:
        raise FileObservationError("watched_folder_changed")
    files, rejected = inventory(folder.path)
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
