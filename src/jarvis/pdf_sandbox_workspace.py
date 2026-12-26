"""Owned temporary directories and ACLs for one PDF job."""

from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
from pathlib import Path
from subprocess import run, CREATE_NO_WINDOW, SubprocessError
from tempfile import TemporaryDirectory
from time import sleep
from uuid import uuid4

from .pdf_protocol import OCR_DIAGNOSTICS
from .pdf_sandbox import PdfSandboxError


def _system_acl():
    kernel = C.WinDLL("kernel32.dll", winmode=0x800)
    get = kernel.GetSystemDirectoryW
    get.argtypes, get.restype = (W.LPWSTR, W.UINT), W.UINT
    path = C.create_unicode_buffer(260)
    if not 0 < get(path, len(path)) < len(path):
        raise PdfSandboxError("PDF system directory unavailable")
    return Path(path.value) / "icacls.exe"


def _grant(principal, path, permissions):
    try:
        result = run([str(_system_acl()), str(path), "/grant", "*" + principal + ":" + permissions, "/Q"],
                     capture_output=True, timeout=8, creationflags=CREATE_NO_WINDOW)
    except SubprocessError as exc:
        raise PdfSandboxError("PDF private ACL failed") from exc
    if result.returncode:
        raise PdfSandboxError("PDF private ACL failed")


@contextmanager
def temporary_profile():
    userenv = C.WinDLL("userenv.dll", winmode=0x800)
    advapi = C.WinDLL("advapi32.dll", winmode=0x800)
    kernel = C.WinDLL("kernel32.dll", winmode=0x800)
    create, delete = userenv.CreateAppContainerProfile, userenv.DeleteAppContainerProfile
    create.argtypes = (W.LPCWSTR, W.LPCWSTR, W.LPCWSTR, C.c_void_p, W.DWORD, C.POINTER(C.c_void_p))
    create.restype = C.c_long
    delete.argtypes, delete.restype = (W.LPCWSTR,), C.c_long
    advapi.ConvertSidToStringSidW.argtypes = (C.c_void_p, C.POINTER(C.c_void_p))
    advapi.ConvertSidToStringSidW.restype = W.BOOL
    advapi.FreeSid.argtypes, advapi.FreeSid.restype = (C.c_void_p,), C.c_void_p
    kernel.LocalFree.argtypes, kernel.LocalFree.restype = (C.c_void_p,), C.c_void_p
    profile = "JarvisPdf." + uuid4().hex
    sid, text = C.c_void_p(), C.c_void_p()
    if create(profile, profile, "Jarvis PDF reader, no network capabilities", None, 0, C.byref(sid)) != 0:
        raise PdfSandboxError("PDF private profile unavailable")
    try:
        if not sid.value or not advapi.ConvertSidToStringSidW(sid, C.byref(text)):
            raise PdfSandboxError("PDF private identity unavailable")
        principal = C.wstring_at(text)
        if not principal.startswith("S-1-15-2-") or not all(c in "S-0123456789" for c in principal):
            raise PdfSandboxError("invalid PDF private identity")
        yield profile, principal
    finally:
        if text.value:
            kernel.LocalFree(text)
        if sid.value:
            advapi.FreeSid(sid)
        if delete(profile) != 0:
            raise PdfSandboxError("PDF private profile cleanup not verified")


@contextmanager
def private_job(stage, request, *, ocr_diagnostics=False):
    directory = TemporaryDirectory(prefix="Jarvis-pdf-job-")
    try:
        root = Path(directory.name).resolve(strict=True)
        runtime, job = root / "runtime", root / "job"
        runtime.mkdir()
        job.mkdir()
        input_file, output_file = job / "request.bin", job / "result.bin"
        stage(runtime)
        with input_file.open("xb") as stream:
            request(stream)
        output_file.touch(exist_ok=False)
        diagnostics = job / OCR_DIAGNOSTICS
        if ocr_diagnostics:
            diagnostics.touch(exist_ok=False)
        with temporary_profile() as (profile, principal):
            for path, mode in ((root, "(RX)"), (runtime, "(OI)(CI)(RX)"), (job, "(RX)"),
                               (input_file, "(R)"), (output_file, "(GR,GW)")):
                _grant(principal, path, mode)
            if ocr_diagnostics:
                _grant(principal, diagnostics, "(GW)")
            yield runtime, job, output_file, profile
    finally:
        for delay in (.1, .25, .5, None):
            try:
                directory.cleanup()
                break
            except PermissionError as exc:
                if delay is None or exc.winerror not in (5, 32, 33):
                    raise
                sleep(delay)
