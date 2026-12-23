"""Developer-only staging for the explicit document isolation experiment."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from uuid import uuid4
import ctypes as C
import ctypes.wintypes as W
import re
import subprocess
import shutil
import stat
import sys


def read_staged_input(root, name, *, expected_bytes):
    """Read only an exact staging leaf under the child working directory."""
    root = Path(root)
    if (root != Path.cwd() or name not in ("input.bin", "input.pdf")
            or type(expected_bytes) is not int or expected_bytes < 1):
        raise ValueError("invalid_staged_input")
    if sys.platform != "win32":
        path = root / name
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("invalid_staged_input")
        with path.open("rb") as stream:
            data = stream.read(expected_bytes + 1)
        if len(data) != expected_bytes:
            raise ValueError("staged_input_size_changed")
        return data
    # The parent created and checked this private directory. Open just that
    # directory, not denied ancestors; keep its handle across the leaf read.
    from jarvis.windows_file_effects import _native, _id, _relative, _read_chunks
    api, nt = _native()
    directory = api.CreateFileW(str(root), 0xA0, 3, None, 3, 0x02200000, None)
    if directory in (None, C.c_void_p(-1).value):
        raise ValueError("staged_directory_unavailable")
    try:
        _id(api, directory, directory=True)
        handle = _relative(nt, directory, name, access=0x81, share=1, regular=True)
        try:
            _id(api, handle, directory=False)
            return b"".join(_read_chunks(api, handle, expected_bytes))
        finally:
            api.CloseHandle(handle)
    finally:
        api.CloseHandle(directory)


def approved_directory(value):
    root = Path(value)
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("absolute_approved_root_required")
    for part in (*reversed(root.parents), root):
        info = part.lstat()
        if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & 0x400):
            raise ValueError("unsafe_approved_root")
    return root


def isolation_root(profile, approved_root):
    if (profile is None) != (approved_root is None):
        raise ValueError("profile_and_approved_root_required_together")
    if profile is None:
        return None
    if sys.platform != "win32":
        raise ValueError("appcontainer_requires_windows")
    from jarvis.document_runtime.windows_job_probe import _profile_name
    _profile_name(profile)
    return approved_directory(approved_root)


@contextmanager
def fixture_directory(root):
    # Windows Python 3.13+ mkdir(0700) changes ACL behavior. Inherit only the
    # explicitly provisioned parent permissions.
    parent = approved_directory(root)
    folder = parent / ("jarvis-probe-" + uuid4().hex)
    folder.mkdir(mode=0o777)
    try:
        yield folder
    finally:
        shutil.rmtree(folder)


@contextmanager
def staging_directory(profile=None, approved_root=None):
    root = isolation_root(profile, approved_root)
    if root is None:
        with TemporaryDirectory() as folder:
            yield Path(folder).resolve()
    else:
        with fixture_directory(root) as folder:
            yield folder

def _delete_reader_profile(name):
    userenv = C.WinDLL("userenv.dll", use_last_error=True)
    delete = userenv.DeleteAppContainerProfile
    delete.argtypes, delete.restype = (W.LPCWSTR,), C.c_long
    if delete(name) != 0:
        raise OSError("temporary_reader_profile_cleanup_failed")


def _create_reader_profile(name):
    userenv = C.WinDLL("userenv.dll", use_last_error=True)
    api = C.WinDLL("advapi32.dll", use_last_error=True)
    kernel = C.WinDLL("kernel32.dll", use_last_error=True)
    create = userenv.CreateAppContainerProfile
    create.argtypes = (W.LPCWSTR, W.LPCWSTR, W.LPCWSTR, C.c_void_p, W.DWORD, C.POINTER(C.c_void_p))
    create.restype = C.c_long
    to_text = api.ConvertSidToStringSidW
    to_text.argtypes, to_text.restype = (C.c_void_p, C.POINTER(C.c_void_p)), W.BOOL
    api.FreeSid.argtypes, api.FreeSid.restype = (C.c_void_p,), C.c_void_p
    kernel.LocalFree.argtypes, kernel.LocalFree.restype = (C.c_void_p,), C.c_void_p
    sid = C.c_void_p()
    if create(name, name, "Temporary Jarvis selected document reader", None, 0, C.byref(sid)) != 0:
        raise OSError("temporary_reader_profile_create_failed")
    try:
        principal = C.c_void_p()
        if not sid.value or not to_text(sid, C.byref(principal)):
            raise OSError("temporary_reader_profile_sid_failed")
        try:
            value = C.wstring_at(principal)
            if not re.fullmatch(r"S-1-15-2(?:-[0-9]+){7}", value):
                raise OSError("temporary_reader_profile_sid_failed")
            return value
        finally:
            kernel.LocalFree(principal)
    except BaseException:
        _delete_reader_profile(name)
        raise
    finally:
        if sid.value:
            api.FreeSid(sid)


@contextmanager
def _temporary_reader_profile():
    name = "JarvisPreview." + uuid4().hex
    principal = _create_reader_profile(name)
    try:
        yield name, principal
    finally:
        _delete_reader_profile(name)


def _grant_reader_scope(root, runtime, workspace, principal):
    get_system_directory = C.WinDLL("kernel32.dll", use_last_error=True).GetSystemDirectoryW
    get_system_directory.argtypes, get_system_directory.restype = (W.LPWSTR, W.UINT), W.UINT
    folder = C.create_unicode_buffer(260)
    size = get_system_directory(folder, len(folder))
    if not 0 < size < len(folder):
        raise OSError("windows_system_directory_unavailable")
    icacls = Path(folder.value) / "icacls.exe"
    for path, mode in ((root, "(RX)"), (runtime, "(OI)(CI)(RX)"), (workspace, "(OI)(CI)(M)")):
        try:
            result = subprocess.run([str(icacls), str(path), "/grant", "*" + principal + ":" + mode, "/Q"],
                                    capture_output=True, timeout=8, creationflags=subprocess.CREATE_NO_WINDOW)
        except subprocess.SubprocessError as exc:
            raise OSError("temporary_reader_scope_grant_failed") from exc
        if result.returncode:
            raise OSError("temporary_reader_scope_grant_failed")


def _cleanup_reader_directory(directory):
    """Allow a stopped reader's Windows image handle time to be released."""
    for delay in (0.1, 0.2, 0.4, 0.8, 1.6, None):
        try:
            directory.cleanup()
            return
        except PermissionError as exc:
            if delay is None or getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            sleep(delay)


@contextmanager
def temporary_reader_scope(stage_runtime):
    """Create only owned ACLs, under a fresh private folder."""
    if sys.platform != "win32":
        raise ValueError("appcontainer_requires_windows")
    directory = TemporaryDirectory(prefix="Jarvis-Selected-Reader-")
    try:
        root = approved_directory(Path(directory.name))
        runtime, workspace = root / "runtime", root / "workspace"
        runtime.mkdir()
        workspace.mkdir()
        stage_runtime(runtime)
        with _temporary_reader_profile() as (profile, principal):
            _grant_reader_scope(root, runtime, workspace, principal)
            yield runtime, workspace, profile
    finally:
        _cleanup_reader_directory(directory)
