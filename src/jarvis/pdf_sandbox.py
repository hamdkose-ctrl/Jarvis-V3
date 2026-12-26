"""Windows PDF worker containment. No unrestricted launcher."""

from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
from pathlib import Path
import os
import subprocess
import sys
from time import monotonic


class PdfSandboxError(RuntimeError):
    pass


class _Basic(C.Structure):
    _fields_ = [("PerProcessUserTimeLimit", C.c_longlong),
                ("PerJobUserTimeLimit", C.c_longlong),
                ("LimitFlags", W.DWORD), ("MinimumWorkingSetSize", C.c_size_t),
                ("MaximumWorkingSetSize", C.c_size_t), ("ActiveProcessLimit", W.DWORD),
                ("Affinity", C.c_size_t), ("PriorityClass", W.DWORD),
                ("SchedulingClass", W.DWORD)]


class _IO(C.Structure):
    _fields_ = [(name, C.c_ulonglong) for name in
                ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                 "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _Extended(C.Structure):
    _fields_ = [("BasicLimitInformation", _Basic), ("IoInfo", _IO),
                ("ProcessMemoryLimit", C.c_size_t), ("JobMemoryLimit", C.c_size_t),
                ("PeakProcessMemoryUsed", C.c_size_t), ("PeakJobMemoryUsed", C.c_size_t)]


class _Startup(C.Structure):
    _fields_ = [("cb", W.DWORD), ("lpReserved", W.LPWSTR), ("lpDesktop", W.LPWSTR),
                ("lpTitle", W.LPWSTR), ("dwX", W.DWORD), ("dwY", W.DWORD),
                ("dwXSize", W.DWORD), ("dwYSize", W.DWORD),
                ("dwXCountChars", W.DWORD), ("dwYCountChars", W.DWORD),
                ("dwFillAttribute", W.DWORD), ("dwFlags", W.DWORD),
                ("wShowWindow", W.WORD), ("cbReserved2", W.WORD),
                ("lpReserved2", C.c_void_p), ("hStdInput", W.HANDLE),
                ("hStdOutput", W.HANDLE), ("hStdError", W.HANDLE)]


class _Process(C.Structure):
    _fields_ = [("hProcess", W.HANDLE), ("hThread", W.HANDLE),
                ("dwProcessId", W.DWORD), ("dwThreadId", W.DWORD)]


class _StartupEx(C.Structure):
    _fields_ = [("StartupInfo", _Startup), ("lpAttributeList", C.c_void_p)]


class _SecurityCapabilities(C.Structure):
    _fields_ = [("AppContainerSid", C.c_void_p), ("Capabilities", C.c_void_p),
                ("CapabilityCount", W.DWORD), ("Reserved", W.DWORD)]


def _profile_name(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 64
            or not value.isascii()
            or not all(c.isalnum() or c in "._-" for c in value)):
        raise ValueError("explicit_appcontainer_profile_required")
    return value


def _minimal_environment(root, windows_root):
    """No inherited credentials, PATH, provider keys or user profile variables."""
    if not isinstance(windows_root, str) or not windows_root or "\0" in windows_root:
        raise PdfSandboxError("systemroot_unavailable")
    base = str(root)
    if "\0" in base:
        raise ValueError("invalid_working_directory")
    # The Windows AppContainer launch needs application data entries. Map
    # them to the explicit staging folder, never to the caller profile.
    pairs = {"SystemRoot": windows_root, "WINDIR": windows_root,
             "TEMP": base, "TMP": base, "USERPROFILE": base,
             "APPDATA": base, "LOCALAPPDATA": base}
    return C.create_unicode_buffer("\0".join(k + "=" + v for k, v in
                                              sorted(pairs.items(), key=lambda item: item[0].casefold())) + "\0\0")


@contextmanager
def _appcontainer(api, profile):
    name = _profile_name(profile)
    userenv = C.WinDLL("userenv", use_last_error=True)
    derive = userenv.DeriveAppContainerSidFromAppContainerName
    derive.argtypes, derive.restype = (W.LPCWSTR, C.POINTER(C.c_void_p)), C.c_long
    security = C.WinDLL("advapi32", use_last_error=True)
    security.FreeSid.argtypes, security.FreeSid.restype = (C.c_void_p,), C.c_void_p
    sid = C.c_void_p()
    if derive(name, C.byref(sid)) < 0 or not sid.value:
        raise PdfSandboxError("appcontainer_sid_unavailable")
    attrs = None
    initialized = False
    try:
        size = C.c_size_t()
        api.InitializeProcThreadAttributeList(None, 1, 0, C.byref(size))
        if not size.value:
            raise PdfSandboxError("appcontainer_attribute_size_unavailable")
        attrs = C.create_string_buffer(size.value)
        if not api.InitializeProcThreadAttributeList(attrs, 1, 0, C.byref(size)):
            raise PdfSandboxError("appcontainer_attribute_init_failed")
        initialized = True
        capabilities = _SecurityCapabilities(sid, None, 0, 0)
        # PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES.
        if not api.UpdateProcThreadAttribute(attrs, 0, 0x00020009,
                C.byref(capabilities), C.sizeof(capabilities), None, None):
            raise PdfSandboxError("appcontainer_attribute_failed")
        startup = _StartupEx()
        startup.StartupInfo.cb = C.sizeof(startup)
        startup.lpAttributeList = C.addressof(attrs)
        yield startup, sid
    finally:
        if initialized:
            api.DeleteProcThreadAttributeList(attrs)
        security.FreeSid(sid)


def _verify_appcontainer(api, process, sid):
    """Inspect the actual suspended process token; a launch flag alone is insufficient."""
    security = C.WinDLL("advapi32", use_last_error=True)
    security.OpenProcessToken.argtypes = (W.HANDLE, W.DWORD, C.POINTER(W.HANDLE))
    security.OpenProcessToken.restype = W.BOOL
    security.GetTokenInformation.argtypes = (W.HANDLE, C.c_int, C.c_void_p,
                                               W.DWORD, C.POINTER(W.DWORD))
    security.GetTokenInformation.restype = W.BOOL
    security.EqualSid.argtypes, security.EqualSid.restype = (C.c_void_p, C.c_void_p), W.BOOL
    token = W.HANDLE()
    if not security.OpenProcessToken(process, 0x8, C.byref(token)):
        raise PdfSandboxError("appcontainer_token_unavailable")
    try:
        result, size = W.DWORD(), W.DWORD()
        if (not security.GetTokenInformation(token, 29, C.byref(result),
                                             C.sizeof(result), C.byref(size))
                or result.value != 1):
            raise PdfSandboxError("appcontainer_token_not_isolated")

        def query(info_class):
            size = W.DWORD()
            security.GetTokenInformation(token, info_class, None, 0, C.byref(size))
            if not 0 < size.value <= 1024 * 1024:
                raise PdfSandboxError("appcontainer_token_info_unavailable")
            data = C.create_string_buffer(size.value)
            if not security.GetTokenInformation(token, info_class, data, size.value, C.byref(size)):
                raise PdfSandboxError("appcontainer_token_info_unavailable")
            return data

        # TOKEN_GROUPS (TokenCapabilities): first DWORD is GroupCount.
        capability_data = query(30)
        if W.DWORD.from_buffer(capability_data).value != 0:
            raise PdfSandboxError("unexpected_appcontainer_capability")
        # TOKEN_APPCONTAINER_INFORMATION contains a PSID.
        identity_data = query(31)
        actual = C.c_void_p.from_buffer(identity_data)
        if not actual.value or not security.EqualSid(actual, sid):
            raise PdfSandboxError("appcontainer_identity_mismatch")
    finally:
        api.CloseHandle(token)


def _job_limits(memory_bytes):
    if (type(memory_bytes) is not int or not 1 <= memory_bytes <= C.c_size_t(-1).value
            ):
        raise ValueError("positive explicit job budgets required")
    result = _Extended()
    result.BasicLimitInformation.LimitFlags = 0x8 | 0x100 | 0x200 | 0x2000
    result.BasicLimitInformation.ActiveProcessLimit = 1
    result.ProcessMemoryLimit = result.JobMemoryLimit = memory_bytes
    return result


def _api():
    if sys.platform != "win32":
        raise PdfSandboxError("Windows Job Object unavailable")
    api = C.WinDLL("kernel32", use_last_error=True)
    def bind(name, result, *args):
        fn = getattr(api, name)
        fn.restype, fn.argtypes = result, args
    ptr = C.c_void_p
    bind("CreateJobObjectW", W.HANDLE, ptr, W.LPCWSTR)
    bind("SetInformationJobObject", W.BOOL, W.HANDLE, C.c_int, ptr, W.DWORD)
    bind("CreateProcessW", W.BOOL, W.LPCWSTR, W.LPWSTR, ptr, ptr, W.BOOL,
         W.DWORD, ptr, W.LPCWSTR, C.POINTER(_Startup), C.POINTER(_Process))
    bind("InitializeProcThreadAttributeList", W.BOOL, ptr, W.DWORD, W.DWORD, C.POINTER(C.c_size_t))
    bind("UpdateProcThreadAttribute", W.BOOL, ptr, W.DWORD, C.c_size_t, ptr,
         C.c_size_t, ptr, C.POINTER(C.c_size_t))
    bind("DeleteProcThreadAttributeList", None, ptr)
    bind("AssignProcessToJobObject", W.BOOL, W.HANDLE, W.HANDLE)
    bind("ResumeThread", W.DWORD, W.HANDLE)
    bind("WaitForSingleObject", W.DWORD, W.HANDLE, W.DWORD)
    bind("GetExitCodeProcess", W.BOOL, W.HANDLE, C.POINTER(W.DWORD))
    bind("TerminateProcess", W.BOOL, W.HANDLE, W.UINT)
    bind("TerminateJobObject", W.BOOL, W.HANDLE, W.UINT)
    bind("CloseHandle", W.BOOL, W.HANDLE)
    return api


def _no_loopback_exemption(windows, sid):
    class _SidEntry(C.Structure):
        _fields_ = [("sid", C.c_void_p), ("attributes", W.DWORD)]

    fw = C.WinDLL("FirewallAPI.dll", winmode=0x800)
    security = C.WinDLL("advapi32.dll", winmode=0x800)
    security.EqualSid.argtypes, security.EqualSid.restype = (C.c_void_p, C.c_void_p), W.BOOL
    windows.GetProcessHeap.restype = W.HANDLE
    windows.HeapFree.argtypes = (W.HANDLE, W.DWORD, C.c_void_p)
    query = fw.NetworkIsolationGetAppContainerConfig
    query.argtypes = (C.POINTER(W.DWORD), C.POINTER(C.POINTER(_SidEntry)))
    query.restype = W.DWORD
    count, entries = W.DWORD(), C.POINTER(_SidEntry)()
    if query(C.byref(count), C.byref(entries)) != 0:
        raise PdfSandboxError("PDF loopback policy unavailable")
    fail = False
    try:
        if count.value and not entries:
            raise PdfSandboxError("PDF loopback policy unavailable")
        for i in range(count.value):
            if entries[i].sid and security.EqualSid(sid, entries[i].sid):
                fail = True
    finally:
        heap = windows.GetProcessHeap()
        if entries:
            for i in range(count.value):
                if entries[i].sid:
                    windows.HeapFree(heap, 0, entries[i].sid)
            windows.HeapFree(heap, 0, entries)
    if fail:
        raise PdfSandboxError("PDF worker has a loopback exemption")


def _drain(api, job, process, assigned):
    if assigned:
        if not api.TerminateJobObject(job, 1):
            raise PdfSandboxError("PDF Job termination could not be verified")
    elif not api.TerminateProcess(process, 1):
        raise PdfSandboxError("PDF suspended process termination could not be verified")
    if api.WaitForSingleObject(process, 0xffffffff) != 0:
        raise PdfSandboxError("PDF worker exit could not be verified")


class PdfJobTimeout(TimeoutError):
    """A verified PDF job exhausted its time allowance."""


def run_pdf_job(executable, arguments, *, cwd, memory_bytes, timeout_seconds, profile, stop):
    """Launch only the dedicated zero-capability AppContainer; never fall back."""
    exe, root = Path(executable), Path(cwd)
    if (not exe.is_absolute() or not exe.is_file() or not root.is_absolute()
            or not root.is_dir() or not 0 < timeout_seconds < 86400):
        raise ValueError("invalid PDF Job configuration")
    _profile_name(profile)
    limits = _job_limits(memory_bytes)
    if stop():
        raise PdfSandboxError("PDF operation cancelled before launch")
    api = _api()
    job = api.CreateJobObjectW(None, None)
    if not job:
        raise PdfSandboxError("PDF Job creation failed")
    process = _Process()
    assigned = finished = False
    try:
        if not api.SetInformationJobObject(job, 9, C.byref(limits), C.sizeof(limits)):
            raise PdfSandboxError("PDF Job limit setup failed")
        env = _minimal_environment(root, os.environ.get("SystemRoot"))
        cmd = C.create_unicode_buffer(subprocess.list2cmdline([str(exe), *arguments]))
        with _appcontainer(api, profile) as (startup, sid):
            _no_loopback_exemption(api, sid)
            if not api.CreateProcessW(str(exe), cmd, None, None, False, 0x08080404,
                    C.cast(env, C.c_void_p), str(root),
                    C.cast(C.byref(startup), C.POINTER(_Startup)), C.byref(process)):
                raise PdfSandboxError(f"PDF AppContainer launch failed: {C.get_last_error()}")
            _verify_appcontainer(api, process.hProcess, sid)
        if not api.AssignProcessToJobObject(job, process.hProcess):
            raise PdfSandboxError("PDF Job assignment failed")
        assigned = True
        if stop() or api.ResumeThread(process.hThread) != 1:
            raise PdfSandboxError("PDF worker not resumed")
        until = monotonic() + timeout_seconds
        while True:
            result = api.WaitForSingleObject(process.hProcess, 50)
            if result == 0:
                finished = True
                break
            if result != 258 or stop():
                raise PdfSandboxError("PDF work did not finish within admission")
            if monotonic() >= until:
                raise PdfJobTimeout("PDF work did not finish within admission")
        status = W.DWORD()
        if stop() or not api.GetExitCodeProcess(process.hProcess, C.byref(status)):
            raise PdfSandboxError("PDF work not verified")
        return status.value
    finally:
        try:
            if process.hProcess and not finished:
                _drain(api, job, process.hProcess, assigned)
        finally:
            if process.hThread:
                api.CloseHandle(process.hThread)
            if process.hProcess:
                api.CloseHandle(process.hProcess)
            api.CloseHandle(job)
