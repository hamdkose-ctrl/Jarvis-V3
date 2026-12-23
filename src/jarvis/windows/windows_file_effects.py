"""Handle-bound Windows file changes.

Native handles are kept through the operation. The fence is not an authority:
the desktop worker uses its existing durable Core intent before mutation.
Local fixed drives, regular files, same-volume moves, no overwrite/delete.
"""
import ctypes as C
from ctypes import wintypes as W
from contextlib import ExitStack
from hashlib import sha256

from jarvis.file_changes import ChangeInput, ChangeKind, observe_after_change, validate_before_change
from jarvis.file_identity import FileObservationError, select_file
from jarvis.windows_file_handles import _IoStatus, _directory, _id, _native, _read_chunks, _relative


class EffectUncertain(FileObservationError):
    """A native effect was attempted; do not repeat without reconciliation."""


class _RenameInfo(C.Structure):
    _fields_ = [("Flags", W.DWORD), ("RootDirectory", W.HANDLE),
                ("FileNameLength", W.DWORD), ("FileName", W.WCHAR * 1)]


def _hash_handle(api, handle, size):
    digest = sha256()
    for chunk in _read_chunks(api, handle, size):
        digest.update(chunk)
    return digest.hexdigest()


def _rename(nt, source, destination, name):
    encoded = name.encode("utf-16-le")
    offset = _RenameInfo.FileName.offset
    buffer = C.create_string_buffer(max(C.sizeof(_RenameInfo), offset + len(encoded) + 2))
    info = _RenameInfo.from_buffer(buffer)
    info.Flags = 0  # ReplaceIfExists = FALSE
    info.RootDirectory = destination
    info.FileNameLength = len(encoded)
    C.memmove(C.addressof(buffer) + offset, encoded, len(encoded))
    status = _IoStatus()
    # Native FileRenameInformation preserves the verified destination handle.
    code = nt.NtSetInformationFile(source, C.byref(status), C.byref(buffer), C.sizeof(buffer), 10)
    if code != 0:
        raise FileObservationError(f"native_rename_failed:{code & 0xffffffff:08x}")


def _write(api, handle, data):
    for offset in range(0, len(data), 65536):
        chunk = data[offset:offset + 65536]
        buffer = C.create_string_buffer(chunk)
        count = W.DWORD()
        if (not api.WriteFile(handle, buffer, len(chunk), C.byref(count), None)
                or count.value != len(chunk)):
            raise FileObservationError("native_write_failed")
    if not api.FlushFileBuffers(handle):
        raise FileObservationError("native_flush_failed")


def execute_candidate(change, *, byte_budget, fence, data=None):
    """Run one verified file change; the caller provides the effect fence."""
    if (not isinstance(change, ChangeInput) or not isinstance(change.kind, ChangeKind)
            or not callable(fence)):
        raise FileObservationError("typed_effect_and_fence_required")
    validate_before_change(change, byte_budget=byte_budget, data=data)
    api, nt = _native()
    attempted = False
    try:
        with ExitStack() as stack:
            dest = _directory(api, nt, stack, change.destination.path, add_file=True)
            dest_id = _id(api, dest, directory=True)
            if dest_id != (change.destination.device, change.destination.inode):
                raise FileObservationError("destination_folder_changed")
            if change.kind is not ChangeKind.CREATE:
                old = change.source.selection
                parent = _directory(api, nt, stack, change.source_folder.path)
                parent_id = _id(api, parent, directory=True)
                if parent_id != (change.source_folder.device, change.source_folder.inode):
                    raise FileObservationError("source_folder_changed")
                source = _relative(nt, parent, old.path.name, access=0x10081, share=1, regular=True)
                stack.callback(api.CloseHandle, source)
                identity = _id(api, source, directory=False)
                if (identity != (old.device, old.inode) or select_file(old.path) != old
                        or _hash_handle(api, source, old.size) != change.digest):
                    raise FileObservationError("effect_source_changed")
            if fence(change) is not True:
                raise FileObservationError("effect_fence_rejected")
            attempted = True
            if change.kind is ChangeKind.CREATE:
                output = _relative(nt, dest, change.name, access=0x82,
                                   share=1, create=True, regular=True)
                stack.callback(api.CloseHandle, output)
                identity = _id(api, output, directory=False)
                _write(api, output, data)
            else:
                # A simple name stays in the source directory when the root is NULL.
                _rename(nt, source, None if parent_id == dest_id else dest, change.name)
        observed = observe_after_change(change, byte_budget=byte_budget)
        out = observed.output.selection
        if (out.device, out.inode) != identity:
            raise FileObservationError("effect_reopen_identity_changed")
        return observed
    except Exception as exc:
        if attempted:
            raise EffectUncertain("native_effect_requires_reconciliation") from exc
        raise
