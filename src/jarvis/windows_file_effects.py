"""Handle-bound Windows file changes and reads.

Native handles are kept through the operation. The fence is not an authority:
the desktop worker uses its existing durable Core intent before mutation.
Local fixed drives, regular files, same-volume moves, no overwrite/delete.
"""
import ctypes as C
from ctypes import wintypes as W
from contextlib import ExitStack, contextmanager
from hashlib import sha256
import sys

from .file_changes import (ChangeInput, ChangeKind,
                           checked_folder_inventory, observe_after_change, validate_before_change)
from .file_identity import FileObservationError, _validate_name, observe_folder, select_file
from .file_documents import read_text_preview
from .windows_file_notification import _FileId, _Attributes


class EffectUncertain(FileObservationError):
    """A native effect was attempted; do not repeat without reconciliation."""


class _UnicodeString(C.Structure):
    _fields_ = [("Length", W.USHORT), ("MaximumLength", W.USHORT),
                ("Buffer", C.c_void_p)]


class _ObjectAttributes(C.Structure):
    _fields_ = [("Length", W.ULONG), ("RootDirectory", W.HANDLE),
                ("ObjectName", C.POINTER(_UnicodeString)), ("Attributes", W.ULONG),
                ("SecurityDescriptor", C.c_void_p), ("SecurityQualityOfService", C.c_void_p)]


class _IoStatus(C.Structure):
    _fields_ = [("StatusOrPointer", C.c_void_p), ("Information", C.c_size_t)]


class _RenameInfo(C.Structure):
    _fields_ = [("Flags", W.DWORD), ("RootDirectory", W.HANDLE),
                ("FileNameLength", W.DWORD), ("FileName", W.WCHAR * 1)]


def _native():
    if sys.platform != "win32":
        raise FileObservationError("windows_effect_unavailable")
    api = C.WinDLL("kernel32", use_last_error=True)
    nt = C.WinDLL("ntdll")
    def bind(dll, name, result, *args):
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = result, args
    ptr, dword_p = C.c_void_p, C.POINTER(W.DWORD)
    bind(api, "GetDriveTypeW", W.UINT, W.LPCWSTR)
    bind(api, "CreateFileW", W.HANDLE, W.LPCWSTR, W.DWORD, W.DWORD,
         ptr, W.DWORD, W.DWORD, W.HANDLE)
    bind(api, "GetFileInformationByHandleEx", W.BOOL, W.HANDLE, C.c_int, ptr, W.DWORD)
    bind(api, "ReadFile", W.BOOL, W.HANDLE, ptr, W.DWORD, dword_p, ptr)
    bind(api, "WriteFile", W.BOOL, W.HANDLE, ptr, W.DWORD, dword_p, ptr)
    bind(api, "FlushFileBuffers", W.BOOL, W.HANDLE)
    bind(api, "CloseHandle", W.BOOL, W.HANDLE)
    bind(nt, "NtCreateFile", C.c_long, C.POINTER(W.HANDLE), W.ULONG,
         C.POINTER(_ObjectAttributes), C.POINTER(_IoStatus), ptr,
         W.ULONG, W.ULONG, W.ULONG, W.ULONG, ptr, W.ULONG)
    bind(nt, "NtSetInformationFile", C.c_long, W.HANDLE, C.POINTER(_IoStatus),
         ptr, W.ULONG, C.c_int)
    return api, nt


def _id(api, handle, *, directory):
    info, attrs = _FileId(), _Attributes()
    if (not api.GetFileInformationByHandleEx(handle, 18, C.byref(info), C.sizeof(info))
            or not api.GetFileInformationByHandleEx(handle, 9, C.byref(attrs), C.sizeof(attrs))):
        raise FileObservationError("effect_handle_identity_unavailable")
    if bool(attrs.attributes & 0x10) != directory or attrs.attributes & 0x400:
        raise FileObservationError("effect_reparse_or_wrong_type")
    inode = int.from_bytes(bytes(info.identifier), "little")
    if not inode:
        raise FileObservationError("effect_handle_identity_unavailable")
    return info.volume, inode


def _relative(nt, parent, name, *, access, share, create=False, regular=False):
    _validate_name(name)
    encoded = name.encode("utf-16-le")
    if len(encoded) > 510:
        raise FileObservationError("invalid_destination_name")
    buf = C.create_string_buffer(encoded + b"\0\0")
    string = _UnicodeString(len(encoded), len(encoded) + 2, C.addressof(buf))
    attrs = _ObjectAttributes(C.sizeof(_ObjectAttributes), parent, C.pointer(string),
                              0x40, None, None)  # OBJ_CASE_INSENSITIVE
    status = _IoStatus()
    handle = W.HANDLE()
    # FILE_SYNCHRONOUS_IO_NONALERT | FILE_OPEN_REPARSE_POINT.
    # FILE_CREATE never opens an existing destination.
    options = 0x200020 | (0x40 if regular else 0)
    code = nt.NtCreateFile(C.byref(handle), access | 0x100000, C.byref(attrs),
                           C.byref(status), None, 0x80 if create else 0,
                           share, 2 if create else 1, options, None, 0)
    if code < 0 or not handle.value:
        raise FileObservationError(f"native_relative_open_failed:{code & 0xffffffff:08x}")
    return handle.value


def _directory(api, nt, stack, path, *, add_file=False):
    if (not path.is_absolute() or len(path.drive) != 2 or path.drive[1] != ":"
            or ".." in path.parts or api.GetDriveTypeW(path.anchor) != 3):
        raise FileObservationError("local_selected_folder_required")
    # Anchor + one relative component at a time. Do not share DELETE.
    root_access = 0xA0 | (2 if add_file and len(path.parts) == 1 else 0)
    handle = api.CreateFileW(path.anchor, root_access, 3, None, 3, 0x02200000, None)
    if handle in (None, C.c_void_p(-1).value):
        raise FileObservationError("effect_root_open_failed")
    stack.callback(api.CloseHandle, handle)
    _id(api, handle, directory=True)
    for index, part in enumerate(path.parts[1:], 1):
        access = 0xA0 | (2 if add_file and index == len(path.parts) - 1 else 0)
        handle = _relative(nt, handle, part, access=access, share=3)
        stack.callback(api.CloseHandle, handle)
        _id(api, handle, directory=True)
    return handle


def _read_chunks(api, handle, size):
    remaining = size
    while True:
        count = min(65536, remaining + 1)
        buffer = C.create_string_buffer(count)
        actual = W.DWORD()
        if not api.ReadFile(handle, buffer, count, C.byref(actual), None):
            raise FileObservationError("effect_read_failed")
        if not actual.value:
            break
        if actual.value > remaining:
            raise FileObservationError("effect_source_size_changed")
        remaining -= actual.value
        yield buffer.raw[:actual.value]
    if remaining:
        raise FileObservationError("effect_source_size_changed")


def _hash_handle(api, handle, size):
    digest = sha256()
    for chunk in _read_chunks(api, handle, size):
        digest.update(chunk)
    return digest.hexdigest()


@contextmanager
def _open_inventory_folder(path):
    api, nt = _native()
    with ExitStack() as stack:
        directory = _directory(api, nt, stack, path)
        yield _id(api, directory, directory=True)


def observe_inventory_folder(path):
    with _open_inventory_folder(path) as native_id:
        folder = observe_folder(path)
        if native_id != (folder.device, folder.inode):
            raise FileObservationError("selected_folder_changed")
        return folder


def read_listed_text(selection, *, byte_budget):
    folder = selection.folder
    with _open_inventory_folder(folder.path) as native_id:
        if native_id != (folder.device, folder.inode):
            raise FileObservationError("selected_folder_changed")
        return read_text_preview(selection.file, byte_budget=byte_budget)


def read_listed_bytes(selection, *, byte_budget):
    from .file_documents import read_selected_bytes

    folder = selection.folder
    if selection.file.path.parent != folder.path:
        raise FileObservationError("listed_file_outside_folder")
    with _open_inventory_folder(folder.path) as native_id:
        if native_id != (folder.device, folder.inode):
            raise FileObservationError("selected_folder_changed")
        return read_selected_bytes(selection.file, byte_budget=byte_budget)


def read_folder_inventory(folder):
    with _open_inventory_folder(folder.path) as native_id:
        if native_id != (folder.device, folder.inode):
            raise FileObservationError("selected_folder_changed")
        return checked_folder_inventory(folder)


@contextmanager
def _open_read_candidate(path):
    api, nt = _native()
    with ExitStack() as stack:
        parent = _directory(api, nt, stack, path.parent)
        source = _relative(nt, parent, path.name, access=0x81, share=1, regular=True)
        stack.callback(api.CloseHandle, source)
        yield api, source


def observe_read_candidate(path):
    """Capture the version selected in the picker using the same native read boundary."""
    with _open_read_candidate(path) as (api, source):
        selection = select_file(path)
        if _id(api, source, directory=False) != (selection.device, selection.inode):
            raise FileObservationError("selection_changed")
        return selection


def read_candidate(selection):
    """Read the explicitly observed version through the native handle chain.

    The caller has already checked the input byte budget. No authority is
    inferred here. Hold every directory and the regular file through reading.
    Deny concurrent write/delete access; do not reopen by pathname for bytes.
    """
    from .file_identity import SelectedFile
    if not isinstance(selection, SelectedFile) or selection.size < 0:
        raise FileObservationError("selection_required")
    with _open_read_candidate(selection.path) as (api, source):
        expected = selection.device, selection.inode
        if (_id(api, source, directory=False) != expected
                or select_file(selection.path) != selection):
            raise FileObservationError("selection_changed")
        raw = b"".join(_read_chunks(api, source, selection.size))
        if (_id(api, source, directory=False) != expected
                or select_file(selection.path) != selection):
            raise FileObservationError("selection_changed")
        return raw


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
