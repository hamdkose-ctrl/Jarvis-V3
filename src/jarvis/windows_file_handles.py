"""Native Windows file handles and identity checks for the existing file path."""
import ctypes as C
from ctypes import wintypes as W
from contextlib import ExitStack, contextmanager
import sys

from .file_identity import FileObservationError, _validate_name, observe_folder, select_file



class _FileId(C.Structure):
    _fields_ = [("volume", C.c_ulonglong), ("identifier", C.c_ubyte * 16)]


class _Attributes(C.Structure):
    _fields_ = [("attributes", W.DWORD), ("tag", W.DWORD)]


class _UnicodeString(C.Structure):
    _fields_ = [("Length", W.USHORT), ("MaximumLength", W.USHORT),
                ("Buffer", C.c_void_p)]


class _ObjectAttributes(C.Structure):
    _fields_ = [("Length", W.ULONG), ("RootDirectory", W.HANDLE),
                ("ObjectName", C.POINTER(_UnicodeString)), ("Attributes", W.ULONG),
                ("SecurityDescriptor", C.c_void_p), ("SecurityQualityOfService", C.c_void_p)]


class _IoStatus(C.Structure):
    _fields_ = [("StatusOrPointer", C.c_void_p), ("Information", C.c_size_t)]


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


@contextmanager
def _open_inventory_folder(path):
    api, nt = _native()
    with ExitStack() as stack:
        directory = _directory(api, nt, stack, path)
        yield _id(api, directory, directory=True)


@contextmanager
def hold_selected_folder(folder):
    """Keep the verified directory handle open until the caller's read finishes."""
    with _open_inventory_folder(folder.path) as native_id:
        if native_id != (folder.device, folder.inode):
            raise FileObservationError("selected_folder_changed")
        yield


def observe_inventory_folder(path):
    with _open_inventory_folder(path) as native_id:
        folder = observe_folder(path)
        if native_id != (folder.device, folder.inode):
            raise FileObservationError("selected_folder_changed")
        return folder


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
