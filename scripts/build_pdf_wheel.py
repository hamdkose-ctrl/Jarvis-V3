"""Build one offline Jarvis Windows x64 wheel from a committed checkout."""
from argparse import ArgumentParser
from hashlib import file_digest
from os import link, name
from pathlib import Path
from platform import machine
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
TAG = "py3-none-win_amd64"


def verify_wheel(wheel, runtime):
    prefix = "jarvis/pdf-native-runtime/"
    if not wheel.name.endswith(f"-{TAG}.whl"):
        raise ValueError("expected a Windows x64 wheel")
    with ZipFile(wheel) as archive:
        names = archive.namelist()
        metadata = [entry for entry in names if entry.count("/") == 1 and entry.endswith(".dist-info/WHEEL")]
        if len(metadata) != 1 or f"Tag: {TAG}" not in archive.read(metadata[0]).decode().splitlines():
            raise ValueError("expected Windows x64 wheel metadata")
        expected = {prefix + path.relative_to(runtime).as_posix(): path
                    for path in runtime.rglob("*") if path.is_file()}
        present = [entry for entry in names if entry.startswith(prefix) and not entry.endswith("/")]
        if not expected or len(present) != len(expected) or set(present) != expected.keys():
            raise ValueError("wheel PDF runtime inventory mismatch")
        for entry, path in expected.items():
            with archive.open(entry) as packaged, path.open("rb") as staged:
                if file_digest(packaged, "sha256").digest() != file_digest(staged, "sha256").digest():
                    raise ValueError("wheel PDF runtime content mismatch")
    with wheel.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _run(*args, cwd=ROOT, **kwargs):
    return subprocess.run(args, cwd=cwd, check=True, timeout=180, **kwargs)


def _snapshot(stage):
    if _run("git", "status", "--porcelain", capture_output=True).stdout:
        raise ValueError("build from a clean committed checkout")
    head = _run("git", "rev-parse", "HEAD", capture_output=True).stdout.decode().strip()
    archive = stage / "source.zip"
    _run("git", "archive", "--format=zip", f"--output={archive}", head, "pyproject.toml", "README.md", "src", "scripts/build_pdf_runtime.py")
    source = stage / "source"
    with ZipFile(archive) as tree:
        tree.extractall(source)
    return source, head


def build_wheel(pdfium, embedded_python, wheelhouse, output, *, ocr_wheel=None, ocr_model=None):
    if (name != "nt" or machine().upper() not in {"AMD64", "X86_64"} or sys.maxsize <= 2**32
            or sys.version_info[:2] != (3, 14) or sys.implementation.name != "cpython"):
        raise ValueError("build requires Windows x64 CPython 3.14")
    if (ocr_wheel is None) != (ocr_model is None):
        raise ValueError("use --ocr-wheel and --ocr-model together")
    ocr = () if ocr_wheel is None else (str(ocr_wheel), str(ocr_model))
    pip = (sys.executable, "-I", "-B", "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-cache-dir")
    offline = ("--no-index", "--only-binary=:all:", "--find-links", str(wheelhouse))
    with TemporaryDirectory(prefix=".jarvis-wheel-", dir=output) as directory:
        stage = Path(directory)
        source, head = _snapshot(stage)
        app = source / "src" / "jarvis"
        _run(sys.executable, "-I", "-B", str(source / "scripts" / "build_pdf_runtime.py"),
             str(pdfium), str(embedded_python), str(app), *ocr)
        tools, wheels = stage / "tools", stage / "wheels"
        _run(*pip, "install", *offline, "--no-compile", "--target", str(tools), "wheel==0.48.0", "packaging==26.4")
        _run(*pip, "wheel", *offline, "--no-deps", "--wheel-dir", str(wheels), str(source))
        original, = wheels.glob("jarvis_v3-*-py3-none-any.whl")
        wheel_cli = "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('wheel',run_name='__main__')"
        _run(sys.executable, "-I", "-B", "-c", wheel_cli, str(tools), "tags", "--platform-tag=win_amd64", "--remove",
             str(original))
        wheel, = wheels.glob(f"jarvis_v3-*-{TAG}.whl")
        digest = verify_wheel(wheel, app / "pdf-native-runtime")
        target = output / wheel.name
        link(wheel, target)
    return head, target, digest


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("pdfium_wheel", "python_embed_zip", "wheelhouse", "output_directory"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--ocr-wheel", type=Path)
    parser.add_argument("--ocr-model", type=Path)
    args = parser.parse_args()
    try:
        paths = [p.resolve(strict=True) for p in (args.pdfium_wheel, args.python_embed_zip,
                                                  args.wheelhouse, args.output_directory)]
        if not all(p.is_dir() for p in paths[2:]):
            raise ValueError("wheelhouse and output must be existing directories")
        head, target, digest = build_wheel(*paths,
            ocr_wheel=args.ocr_wheel.resolve(strict=True) if args.ocr_wheel else None,
            ocr_model=args.ocr_model.resolve(strict=True) if args.ocr_model else None)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error)) from error
    print(f"Source: {head}\nWheel: {target.name}\nSHA-256: {digest}")


if __name__ == "__main__":
    main()
