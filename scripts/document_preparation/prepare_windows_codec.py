"""Private development runtime for the Windows synthetic codec acceptance.

The standard Windows venv launcher may start a second process; it cannot be
the direct child of the one-process Job Object. Do not loosen the job limit.
"""
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
from tempfile import mkdtemp


HERE = Path(__file__).resolve().parent


def provision():
    if (sys.platform != "win32" or sys.version_info[:2] != (3, 14)
            or sysconfig.get_platform() != "win-amd64"
            or sysconfig.get_config_var("Py_GIL_DISABLED")):
        raise RuntimeError("standard Windows CPython 3.14 x64 required")
    base = Path(sys.base_prefix).resolve()
    real_exe = base / "python.exe"
    if Path(sys._base_executable).resolve() != real_exe:
        raise RuntimeError("standard CPython installation required")
    root = Path(mkdtemp(prefix="Jarvis15-CodecNative314-")).resolve()
    for name in ("python.exe", "python3.dll", "python314.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        if (base / name).is_file():
            shutil.copy2(base / name, root / name)

    def skip(directory, names):
        # Do not copy developer packages, cache contents, or linked directories.
        return {name for name in names if name in {"site-packages", "__pycache__"}
                or (Path(directory) / name).is_symlink() or (Path(directory) / name).is_junction()}

    for name in ("Lib", "DLLs"):
        shutil.copytree(base / name, root / name, ignore=skip)
    executable = root / "python.exe"
    subprocess.run([executable, "-I", "-m", "ensurepip", "--default-pip"], check=True)
    subprocess.run([executable, "-I", "-m", "pip", "--isolated", "install", "--disable-pip-version-check",
                    "--no-input", "--require-hashes", "--only-binary=:all:",
                    "-r", HERE / "requirements-win314.txt"], check=True)
    subprocess.run([executable, "-I", "-m", "pip", "check"], check=True)
    return executable


if __name__ == "__main__":
    print(provision(), flush=True)
