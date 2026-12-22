"""15.5: candidate single Windows directory notification source.

One outstanding native request, no autonomous thread, timer or task engine.
A notification is only an invalidation signal: the existing folder snapshot
must be reconciled. Path/handle admission is still subject to final Core scope
and native handle validation at integration. Local fixed drives only.
"""
import ctypes as C
from ctypes import wintypes as W
from enum import StrEnum
from time import monotonic
import sys

from .file_changes import FolderIdentity, observe_folder
from .file_documents import FileObservationError


class DirectorySignal(StrEnum):
    CHANGED = "changed"
    RESCAN = "rescan"
    TIMEOUT = "timeout"


class _Overlapped(C.Structure):
    _fields_ = [("Internal", C.c_size_t), ("InternalHigh", C.c_size_t),
                ("Offset", W.DWORD), ("OffsetHigh", W.DWORD), ("hEvent", W.HANDLE)]


class _FileId(C.Structure):
    _fields_ = [("volume", C.c_ulonglong), ("identifier", C.c_ubyte * 16)]


class _Attributes(C.Structure):
    _fields_ = [("attributes", W.DWORD), ("tag", W.DWORD)]


def _completion_signal(ok, error, transferred):
    if ok:
        return DirectorySignal.CHANGED if transferred else DirectorySignal.RESCAN
    if error == 1022:  # ERROR_NOTIFY_ENUM_DIR
        return DirectorySignal.RESCAN
    raise FileObservationError(f"directory_notification_failed:{error}")


def _api():
    if sys.platform != "win32":
        raise FileObservationError("windows_notification_unavailable")
    api = C.WinDLL("kernel32", use_last_error=True)
    def bind(name, result, *arguments):
        fn = getattr(api, name)
        fn.restype, fn.argtypes = result, arguments
    ptr = C.c_void_p
    op = C.POINTER(_Overlapped)
    dword_ptr = C.POINTER(W.DWORD)
    bind("GetDriveTypeW", W.UINT, W.LPCWSTR)
    bind("CreateFileW", W.HANDLE, W.LPCWSTR, W.DWORD, W.DWORD, ptr, W.DWORD, W.DWORD, W.HANDLE)
    bind("CreateEventW", W.HANDLE, ptr, W.BOOL, W.BOOL, W.LPCWSTR)
    bind("GetFileInformationByHandleEx", W.BOOL, W.HANDLE, C.c_int, ptr, W.DWORD)
    bind("ReadDirectoryChangesW", W.BOOL, W.HANDLE, ptr, W.DWORD, W.BOOL, W.DWORD,
         dword_ptr, op, ptr)
    bind("WaitForSingleObject", W.DWORD, W.HANDLE, W.DWORD)
    bind("GetOverlappedResult", W.BOOL, W.HANDLE, op, dword_ptr, W.BOOL)
    bind("CancelIoEx", W.BOOL, W.HANDLE, op)
    bind("CloseHandle", W.BOOL, W.HANDLE)
    return api


class WindowsDirectoryNotification:
    """Explicit, one-shot lifetime. Call from a bounded worker, not the UI.

    On cancellation, wait for native completion before releasing the buffer;
    a broken driver can delay that drain. No subsequent request is started.
    """
    def __init__(self, folder, *, buffer_bytes=16384):
        if not isinstance(folder, FolderIdentity):
            raise FileObservationError("folder_identity_required")
        if type(buffer_bytes) is not int or not 1024 <= buffer_bytes <= 65536 or buffer_bytes % 4:
            raise FileObservationError("invalid_notification_buffer")
        self.folder = folder
        self._buffer = (W.DWORD * (buffer_bytes // 4))()
        self._op = _Overlapped()
        self._api = None
        self._directory = None
        self._event = None
        self._pending = False
        self._used = False

    def _check_identity(self):
        info, attrs = _FileId(), _Attributes()
        api = self._api
        if (not api.GetFileInformationByHandleEx(self._directory, 18, C.byref(info), C.sizeof(info))
                or not api.GetFileInformationByHandleEx(self._directory, 9, C.byref(attrs), C.sizeof(attrs))):
            raise FileObservationError("notification_handle_identity_unavailable")
        if (not attrs.attributes & 0x10 or attrs.attributes & 0x400
                or info.volume != self.folder.device
                or int.from_bytes(bytes(info.identifier), "little") != self.folder.inode
                or observe_folder(self.folder.path) != self.folder):
            raise FileObservationError("watched_folder_changed")

    def __enter__(self):
        if self._used:
            raise FileObservationError("notification_already_used")
        self._used = True
        self._api = api = _api()
        path = self.folder.path
        if (len(path.drive) != 2 or path.drive[1] != ":" or api.GetDriveTypeW(path.anchor) != 3
                or observe_folder(path) != self.folder):
            raise FileObservationError("local_selected_folder_required")
        try:
            # FILE_LIST_DIRECTORY, share read/write (not delete),
            # OPEN_EXISTING, BACKUP_SEMANTICS | OVERLAPPED | OPEN_REPARSE_POINT.
            handle = api.CreateFileW(str(path), 1, 3, None, 3, 0x42200000, None)
            if handle in (None, C.c_void_p(-1).value):
                raise FileObservationError(f"notification_open_failed:{C.get_last_error()}")
            self._directory = handle
            self._check_identity()
            event = api.CreateEventW(None, True, False, None)
            if not event:
                raise FileObservationError("notification_event_failed")
            self._event = event
            self._op.hEvent = event
            # Only immediate name/attribute/size/write changes. No recursive scan.
            ok = api.ReadDirectoryChangesW(handle, C.byref(self._buffer), C.sizeof(self._buffer),
                                           False, 0x1F, None, C.byref(self._op), None)
            if not ok and C.get_last_error() != 997:
                raise FileObservationError(f"notification_start_failed:{C.get_last_error()}")
            self._pending = True
            return self
        except BaseException:
            self.close()
            raise

    def _complete(self, *, cancel):
        transferred = W.DWORD()
        if cancel:
            # CancelIoEx may race a normal completion. The result, not the
            # cancellation request, is the lifetime boundary for OVERLAPPED.
            self._api.CancelIoEx(self._directory, C.byref(self._op))
        ok = self._api.GetOverlappedResult(self._directory, C.byref(self._op),
                                          C.byref(transferred), True)
        error = 0 if ok else C.get_last_error()
        self._pending = False
        return ok, error, transferred.value

    def wait(self, timeout_ms, *, cancelled=None):
        if not self._pending:
            raise FileObservationError("notification_not_pending")
        if type(timeout_ms) is not int or not 0 <= timeout_ms < 0xFFFFFFFF:
            raise FileObservationError("invalid_notification_timeout")
        deadline = monotonic() + timeout_ms / 1000
        while True:
            if cancelled is not None and cancelled():
                raise FileObservationError("watch_cancelled")
            remaining = max(0, round((deadline - monotonic()) * 1000))
            interval = remaining if cancelled is None else min(100, remaining)
            result = self._api.WaitForSingleObject(self._event, interval)
            if result != 258 or interval == remaining:
                break
        if result == 258:
            ok, error, transferred = self._complete(cancel=True)
            self._check_identity()
            if not ok and error == 995:  # ERROR_OPERATION_ABORTED
                return DirectorySignal.TIMEOUT
            return _completion_signal(ok, error, transferred)
        if result != 0:
            error = C.get_last_error()
            self._complete(cancel=True)
            raise FileObservationError(f"notification_wait_failed:{error}")
        ok, error, transferred = self._complete(cancel=False)
        self._check_identity()
        return _completion_signal(ok, error, transferred)

    def close(self):
        if self._pending:
            self._complete(cancel=True)
        if self._event is not None:
            self._api.CloseHandle(self._event)
            self._event = None
        if self._directory is not None:
            self._api.CloseHandle(self._directory)
            self._directory = None

    def __exit__(self, *exc):
        self.close()
