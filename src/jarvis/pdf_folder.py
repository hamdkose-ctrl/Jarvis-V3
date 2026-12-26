"""Read-only aggregation of the existing protected PDF search in one selected folder."""
from dataclasses import dataclass, field
import os
from pathlib import Path
import stat
from time import monotonic

from .pdf_input import PdfInput
from .pdf_protocol import PdfCommand
from .pdf_runtime import PdfRuntimeUnavailable, run_pdf
from .pdf_sandbox import PdfJobTimeout
from .windows_device import WindowsDevice


@dataclass(frozen=True, slots=True)
class PdfFolderResult:
    path: Path = field(repr=False)
    matches: tuple[tuple[PdfInput, int], ...] = field(repr=False)
    issues: tuple[tuple[str, str], ...] = field(repr=False)
    scanned: int
    limited: bool


def _checked_entry(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise OSError("not an ordinary local PDF")
    return WindowsDevice._saved_file_identity(info)


def _cancelled(stop):
    if stop.is_set():
        raise OSError("PDF folder search cancelled")


def search_pdf_folder(bundle, selected, command, *, budget, stop):
    """No recursion or retained document text. Keep the directory pinned during the scan."""
    if type(command) is not PdfCommand or command.kind != "find":
        raise ValueError("folder search requires one literal query")
    rows, issues = [], []
    scanned, remaining, limited = 0, budget.output_bytes, False
    deadline = monotonic() + budget.seconds
    _cancelled(stop)
    with WindowsDevice._pinned_folder(selected) as folder, os.scandir(folder) as entries:
        for entry in entries:
            _cancelled(stop)
            if monotonic() >= deadline:
                limited = True
                break
            if Path(entry.name).suffix.casefold() != ".pdf":
                continue
            if remaining <= 0:
                limited = True
                break
            path = folder / entry.name
            try:
                if entry.is_dir(follow_symlinks=False):
                    continue
                identity = _checked_entry(path)
                source, found = run_pdf(bundle, str(path), command, expected=None,
                                        expected_identity=identity, budget=budget, stop=stop, deadline=deadline)
            except PdfJobTimeout:
                _cancelled(stop)
                issues.append((entry.name, "partial"))
                limited = True
                break
            except PdfRuntimeUnavailable:
                raise
            except (OSError, ValueError):
                _cancelled(stop)
                issues.append((entry.name, "unread"))
                remaining -= len(entry.name.encode()) + 128
            else:
                _cancelled(stop)
                scanned += 1
                if not found.complete or found.no_text:
                    issues.append((entry.name, "no_text" if len(found.no_text) == found.page_count else "partial"))
                    remaining -= len(entry.name.encode()) + 128
                cost = len(str(source.path).encode()) + 256
                take = min(len(found.matches), max(0, remaining // cost))
                rows.extend((source, page) for page, _ in found.matches[:take])
                remaining -= take * cost
                if take < len(found.matches):
                    limited = True
                    break
                continue
            scanned += 1
            if remaining <= 0:
                limited = True
                break
    _cancelled(stop)
    return PdfFolderResult(folder, tuple(rows), tuple(issues), scanned, limited)
