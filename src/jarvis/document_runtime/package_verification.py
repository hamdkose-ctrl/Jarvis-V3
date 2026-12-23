"""Copy and verify the approved document package snapshot."""
from hashlib import sha256
import json
from ntpath import isreserved
from stat import S_ISDIR, S_ISREG

from jarvis.file_documents import FileObservationError


GUEST_SHA256 = "3b46335bd925b9e670b4a951152fe5cce02b713d49e94e51fd740778748be95c"


def _stage_verified_package(package, staged, expected_digest, *, builder_base=False):
    """Copy only fixture bytes and map only the verified private snapshot."""
    if (type(expected_digest) is not str or len(expected_digest) != 64
            or any(ch not in "0123456789abcdef" for ch in expected_digest)):
        raise FileObservationError("invalid_sandbox_fixture_package_digest")
    directories = [package]
    rows, seen = [], set()
    remaining = 256 * 1024 * 1024
    try:
        while directories:
            for path in directories.pop().iterdir():
                rel = path.relative_to(package)
                label = rel.as_posix()
                key = label.casefold()
                info = path.lstat()
                if (len(seen) >= 2048 or len(rel.parts) > 24 or key in seen
                        or isreserved(path.name) or getattr(info, "st_file_attributes", 0) & 0x400):
                    raise FileObservationError("unsafe_sandbox_fixture_package_entry")
                seen.add(key)
                if S_ISDIR(info.st_mode):
                    directories.append(path)
                    continue
                if not S_ISREG(info.st_mode) or info.st_size > remaining:
                    raise FileObservationError("unsafe_sandbox_fixture_package_entry")
                target = staged / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                digest, size = sha256(), 0
                with path.open("rb") as source, target.open("xb") as output:
                    while chunk := source.read(1024 * 1024):
                        size += len(chunk)
                        if size > info.st_size:
                            raise FileObservationError("sandbox_fixture_package_changed")
                        digest.update(chunk)
                        output.write(chunk)
                if size != info.st_size:
                    raise FileObservationError("sandbox_fixture_package_changed")
                remaining -= size
                rows.append((label, size, digest.hexdigest()))
    except OSError as exc:
        raise FileObservationError("sandbox_fixture_package_unavailable") from exc
    snapshot = json.dumps(sorted(rows), separators=(",", ":")).encode("ascii")
    workbook_entry = "source.zip" if builder_base else "source/src/jarvis/document_runtime/workbook_worker.py"
    if (not any(name == workbook_entry for name, _, _ in rows)
            or sha256(snapshot).hexdigest() != expected_digest):
        raise FileObservationError("sandbox_fixture_package_mismatch")
