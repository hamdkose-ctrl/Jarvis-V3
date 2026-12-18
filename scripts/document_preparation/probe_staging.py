"""Developer-only staging for the explicit document isolation experiment."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import ctypes as C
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
    from windows_job_probe import _profile_name
    _profile_name(profile)
    return approved_directory(approved_root)


@contextmanager
def fixture_directory(root):
    # Windows Python 3.13+ mkdir(0700) changes ACL behavior. Inherit only the
    # explicit developer-provisioned parent permissions; never grant new ACLs.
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
