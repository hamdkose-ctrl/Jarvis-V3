"""Build a pinned, offline developer document bundle without installing it."""
import argparse
from hashlib import file_digest, sha256
from io import BytesIO
import json
from ntpath import isreserved
from pathlib import Path, PurePosixPath
import re
from stat import S_IFMT, S_IFREG, S_ISREG
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from probe_staging import approved_directory
from sandbox_fixture_lifecycle import _stage_verified_package

HERE = Path(__file__).resolve().parent
PACKAGE_LIMIT = 256 * 1024 * 1024


def _checked_file(path, digest):
    info = path.lstat()
    if not S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError("unsafe_bundle_entry")
    with path.open("rb") as stream:
        raw = stream.read(PACKAGE_LIMIT + 1)
    if len(raw) > PACKAGE_LIMIT or sha256(raw).hexdigest() != digest:
        raise ValueError("component_digest_mismatch")
    return raw


def _wheel_files(raw, digest):
    if sha256(raw).hexdigest() != digest:
        raise ValueError("component_digest_mismatch")
    with ZipFile(BytesIO(raw)) as wheel:
        results, seen = [], set()
        for item in wheel.infolist():
            name = item.filename
            parts = PurePosixPath(name).parts
            if (not parts or any(x in ("", ".", "..") or isreserved(x) for x in name.rstrip("/").split("/"))
                    or any(ord(ch) < 32 for ch in name) or chr(92) in name
                    or name.startswith("/") or ":" in name or name.casefold() in seen
                    or (not item.is_dir() and S_IFMT(item.external_attr >> 16) not in (0, S_IFREG))):
                raise ValueError("unsafe_bundle_entry")
            seen.add(name.casefold())
            if not item.is_dir():
                results.append((name, wheel.read(item)))
        return results


def _write_source(stream, entries):
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as target:
        for name, data in sorted(entries.items()):
            target.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)


def _source_files(repo, revision):
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise ValueError("full_source_revision_required")
    result = subprocess.run(["git", "archive", "--format=zip", revision, "src", "scripts/document_preparation"],
                            cwd=repo, capture_output=True, check=True)
    with ZipFile(BytesIO(result.stdout)) as source:
        return {item.filename: source.read(item) for item in source.infolist()
                if not item.is_dir() and not PurePosixPath(item.filename).name.startswith("test_")
                and not item.filename.endswith("/ready_document_components.json")}


def prepare_bundle(base, wheelhouse, ocr, repo, revision, destination):
    pins = json.loads((HERE / "ready_document_components.json").read_text(encoding="ascii"))
    roots = [approved_directory(Path(p).absolute()) for p in (base, wheelhouse, ocr, repo)]
    base, wheelhouse, ocr, repo = roots
    destination = Path(destination).absolute()
    approved_directory(destination.parent)
    if destination.exists() or destination.is_symlink() or isreserved(destination.name):
        raise ValueError("bundle_destination_unavailable")
    entries = _source_files(repo, revision)
    claimed = {name.casefold() for name in entries}
    with TemporaryDirectory(prefix="jarvis-doc-build-", dir=destination.parent) as scratch:
        stage = Path(scratch) / "package"
        _stage_verified_package(base, stage, pins["base"])
        for name, expected in sorted(pins["wheels"].items()):
            native = name.startswith(("pillow-", "pypdfium2-"))
            for member, data in _wheel_files(_checked_file(wheelhouse / name, expected), expected):
                if native:
                    leaf = stage / "py" / member
                    leaf.parent.mkdir(parents=True, exist_ok=True)
                    with leaf.open("xb") as stream:
                        stream.write(data)
                else:
                    key = "scripts/document_preparation/docling_site/" + member
                    if key.casefold() in claimed:
                        raise ValueError("unsafe_bundle_entry")
                    claimed.add(key.casefold())
                    entries[key] = data
        for name, expected in pins["ocr"].items():
            with (stage / "assets" / name).open("xb") as stream:
                stream.write(_checked_file(ocr / name, expected))
        with (stage / "source.zip").open("wb") as stream:
            _write_source(stream, entries)
        rows = []
        for leaf in stage.rglob("*"):
            if leaf.is_file():
                with leaf.open("rb") as stream:
                    rows.append((leaf.relative_to(stage).as_posix(), leaf.stat().st_size,
                                 file_digest(stream, "sha256").hexdigest()))
        if sum(row[1] for row in rows) > PACKAGE_LIMIT:
            raise ValueError("bundle_size_exceeded")
        fingerprint = sha256(json.dumps(sorted(rows), separators=(",", ":")).encode("ascii")).hexdigest()
        stage.rename(destination)
    return fingerprint


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("base", "wheelhouse", "ocr", "repo", "destination"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--revision", required=True)
    args = parser.parse_args()
    print(prepare_bundle(**vars(args)))


if __name__ == "__main__":
    main()
