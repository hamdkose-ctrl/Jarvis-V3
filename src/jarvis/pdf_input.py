"""Bind the PDF worker to one current, held, read-only source."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import file_digest
import os
from pathlib import Path

from .windows_device import WindowsDevice


@dataclass(frozen=True, slots=True)
class PdfInput:
    path: Path = field(repr=False)
    file_identity: str = field(repr=False)
    content_sha256: str = field(repr=False)


@contextmanager
def open_pdf_input(value, *, expected=None, expected_identity=None, max_bytes=None):
    """Yield only a fixed-drive source; do not decode or launch a document."""
    if expected is not None and type(expected) is not PdfInput:
        raise ValueError("invalid PDF source proof")
    if max_bytes is not None and (type(max_bytes) is not int or max_bytes < 1):
        raise ValueError("invalid PDF reader byte budget")
    with WindowsDevice._checked_local_file(value, ".pdf") as (path, fd, opened):
        if max_bytes is not None and opened.st_size > max_bytes:
            raise OSError("PDF exceeds current worker capacity")
        file_identity = WindowsDevice._saved_file_identity(opened)
        if expected_identity is not None and file_identity != expected_identity:
            raise OSError("PDF folder entry was replaced")
        if expected is not None and (path != expected.path or file_identity != expected.file_identity):
            raise OSError("PDF source was replaced")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            if stream.read(5) != b"%PDF-":
                raise ValueError("unrecognized PDF header")
            stream.seek(0)
            digest = file_digest(stream, "sha256").hexdigest()
            stream.seek(0)
            current = PdfInput(path, file_identity, digest)
            if expected is not None and current != expected:
                raise OSError("PDF source content changed")
            WindowsDevice._verify_file_entry(path, opened)
            yield current, stream
