"""Developer-only staging for the explicit document isolation experiment."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
import shutil
import stat
import sys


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
