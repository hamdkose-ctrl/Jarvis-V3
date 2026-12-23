"""Prepare only the pinned, installer-free Python runtime for Sandbox fixtures."""
import argparse
from hashlib import sha256
from io import BytesIO
from ntpath import isreserved
from pathlib import Path
from stat import S_IFMT, S_IFREG, S_ISREG
from zipfile import ZipFile

from jarvis.document_runtime.isolated_workspace import approved_directory


# python.org release 3.14.11, Windows embeddable package (x86-64).
ARCHIVE_SHA256 = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
ARCHIVE_LIMIT = 16 * 1024 * 1024
EXPANDED_LIMIT = 64 * 1024 * 1024
REQUIRED_FILES = frozenset(("LICENSE.txt", "python.exe", "python314.dll", "python314.zip",
                            "vcruntime140.dll", "vcruntime140_1.dll", "python314._pth"))
GUEST_PATHS = b"python314.zip\n.\nC:\\JarvisLab\\src\nC:\\JarvisLab\\scripts\\document_preparation\n"


def prepare_python(archive, output):
    source = Path(archive).absolute()
    target = Path(output).absolute()
    approved_directory(source.parent)
    approved_directory(target.parent)
    info = source.lstat()
    if not S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError("unsafe_python_archive")
    if isreserved(target.name) or not target.name:
        raise ValueError("unsafe_python_output")
    with source.open("rb") as stream:
        data = stream.read(ARCHIVE_LIMIT + 1)
    if len(data) > ARCHIVE_LIMIT or sha256(data).hexdigest() != ARCHIVE_SHA256:
        raise ValueError("python_archive_digest_mismatch")
    # Inspect and read from the same verified bytes. No executable is run here.
    with ZipFile(BytesIO(data)) as bundle:
        entries = bundle.infolist()
        if len(entries) > 64 or sum(entry.file_size for entry in entries) > EXPANDED_LIMIT:
            raise ValueError("python_archive_budget_exceeded")
        names, folded = set(), set()
        for entry in entries:
            name = entry.filename
            if (not name or "/" in name or chr(92) in name or isreserved(name)
                    or entry.is_dir() or name.casefold() in folded
                    or S_IFMT(entry.external_attr >> 16) not in (0, S_IFREG)):
                raise ValueError("unsafe_python_archive_entry")
            names.add(name)
            folded.add(name.casefold())
        if not REQUIRED_FILES <= names:
            raise ValueError("python_archive_missing_runtime")
        files = [(entry.filename, GUEST_PATHS if entry.filename == "python314._pth" else bundle.read(entry))
                 for entry in entries]
    # No overwrites; a partial write is not runnable through the managed package's digest gate.
    target.mkdir()
    for name, content in files:
        with (target / name).open("xb") as stream:
            stream.write(content)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    prepare_python(args.archive, args.output)


if __name__ == "__main__":
    main()
