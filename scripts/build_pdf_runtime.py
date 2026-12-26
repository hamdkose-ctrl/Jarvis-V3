"""Build the private Windows PDF runtime from pinned offline vendor packages."""

from hashlib import file_digest
from json import dumps
from pathlib import Path, PurePosixPath
from shutil import rmtree
from sys import argv
from tempfile import mkdtemp
from zipfile import ZipFile


PYTHON = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
PDFIUM = "20b6c37a2e88c2f8a446f4c64fa782fb55851202026bff743583be7ea7be47dc"
NAME = "pdf-native-runtime"
TESSEROCR = "385820149f88e1a423a0109b6ccd5b0025400f2a3ec30e4de5bdf5a5b06d2442"
TESSDATA = "e0c3338dc17503dc7d335a507c9ae01b2b46cfd07561171e1e1ac55d85e8e438"
TESSDATA_LICENSE = "a6cba85bc92e0cff7a450b1d873c0eaa2e9fc96bf472df0247a26bec77bf3ff9"
TESSEROCR_PARTS = frozenset(("tesserocr", "tesserocr.libs", "tesserocr-2.13.0.dist-info"))
PYTHON_FILES = frozenset(("python.exe", "python314.dll", "python3.dll", "vcruntime140.dll",
                        "vcruntime140_1.dll", "python314.zip", "python314._pth", "LICENSE.txt",
                        "_ctypes.pyd", "libffi-8.dll", "unicodedata.pyd", "_bz2.pyd",
                        "_lzma.pyd", "_zstd.pyd", "select.pyd", "_socket.pyd", "_struct.pyd"))
PDFIUM_PARTS = frozenset(("pypdfium2", "pypdfium2_raw", "pypdfium2_cfg", "pypdfium2-5.16.0.dist-info"))


def _hash(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _copy_package(file, destination, wanted):
    with ZipFile(file) as archive:
        for name in archive.namelist():
            path = PurePosixPath(name)
            if name.endswith("/") or not wanted(path):
                continue
            if path.is_absolute() or any(p == ".." or ":" in p or "\\" in p for p in path.parts):
                raise ValueError("invalid vendor package entry")
            target = destination.joinpath(*path.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(name) as source, target.open("xb") as stream:
                while block := source.read(1 << 20):
                    stream.write(block)


def validate_ocr(wheel, model):
    if (wheel is None) != (model is None):
        raise ValueError("Tesseract wheel and Turkish OCR model must be supplied together")
    if wheel is None:
        return
    license_file = model.with_name("LICENSE.tessdata-best")
    for path, expected, name in ((wheel, TESSEROCR, "Tesseract"),
                                 (model, TESSDATA, "Turkish OCR model"),
                                 (license_file, TESSDATA_LICENSE, "OCR model license")):
        if _hash(path) != expected:
            raise ValueError(f"{name} archive hash mismatch")


def build(pdfium, python, app, wheel=None, model=None):
    target = app / NAME
    if target.exists() or target.is_symlink():
        raise ValueError("runtime destination already exists")
    for file, expected, name in ((pdfium, PDFIUM, "PDFium"), (python, PYTHON, "Python")):
        if _hash(file) != expected:
            raise ValueError(f"{name} archive hash mismatch")
    validate_ocr(wheel, model)
    stage = Path(mkdtemp(prefix=".jarvis-pdf-build-", dir=app))
    try:
        _copy_package(python, stage, lambda path: path.as_posix() in PYTHON_FILES)
        _copy_package(pdfium, stage, lambda path: path.parts[0] in PDFIUM_PARTS)
        if wheel is not None:
            _copy_package(wheel, stage, lambda path: path.parts[0] in TESSEROCR_PARTS)
            data = stage / "ocr-tessdata"
            data.mkdir()
            (data / "tur.traineddata").write_bytes(model.read_bytes())
            (data / "LICENSE").write_bytes(model.with_name("LICENSE.tessdata-best").read_bytes())
        guest = stage / "jarvis"
        guest.mkdir()
        for name in ("__init__.py", "pdf_native_worker.py", "pdf_protocol.py"):
            (guest / name).write_bytes((app / name).read_bytes())
        hashes = {p.relative_to(stage).as_posix(): _hash(p) for p in stage.rglob("*") if p.is_file()}
        (stage / "hashes.json").write_text(dumps(hashes, sort_keys=True), encoding="utf-8")
        stage.rename(target)
    finally:
        if stage.exists():
            rmtree(stage)


if __name__ == "__main__":
    if len(argv) not in (4, 6):
        raise SystemExit("usage: build_pdf_runtime.py PDFIUM_WHEEL PYTHON_EMBED_ZIP APP_DIRECTORY [OCR_WHEEL OCR_MODEL]")
    try:
        build(*(Path(value).absolute() for value in argv[1:3]), Path(argv[3]).resolve(strict=True),
              *(Path(value).resolve(strict=True) for value in argv[4:]))
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
