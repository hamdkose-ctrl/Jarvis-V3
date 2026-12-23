"""Developer-only Windows process resource containment experiment.

Default mode is resource containment only. An explicitly provisioned, zero-
capability AppContainer profile can be tested; no automatic ACL grants or
profile creation. Do not pass untrusted documents before real acceptance.
One suspended process, assigned before resume; no child process permitted.
No shell, automatic install, or runtime/Scheduler registration.
"""
from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
from pathlib import Path
import os
import subprocess
import sys


class JobFailure(RuntimeError):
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
        raise JobFailure("systemroot_unavailable")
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
    # Use an externally provisioned profile only; do not create profiles,
    # grant directory permissions, change firewall rules or exempt loopback.
    name = _profile_name(profile)
    userenv = C.WinDLL("userenv", use_last_error=True)
    derive = userenv.DeriveAppContainerSidFromAppContainerName
    derive.argtypes, derive.restype = (W.LPCWSTR, C.POINTER(C.c_void_p)), C.c_long
    security = C.WinDLL("advapi32", use_last_error=True)
    security.FreeSid.argtypes, security.FreeSid.restype = (C.c_void_p,), C.c_void_p
    sid = C.c_void_p()
    if derive(name, C.byref(sid)) < 0 or not sid.value:
        raise JobFailure("appcontainer_sid_unavailable")
    attrs = None
    initialized = False
    try:
        size = C.c_size_t()
        api.InitializeProcThreadAttributeList(None, 1, 0, C.byref(size))
        if not size.value:
            raise JobFailure("appcontainer_attribute_size_unavailable")
        attrs = C.create_string_buffer(size.value)
        if not api.InitializeProcThreadAttributeList(attrs, 1, 0, C.byref(size)):
            raise JobFailure("appcontainer_attribute_init_failed")
        initialized = True
        capabilities = _SecurityCapabilities(sid, None, 0, 0)
        # PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES.
        if not api.UpdateProcThreadAttribute(attrs, 0, 0x00020009,
                C.byref(capabilities), C.sizeof(capabilities), None, None):
            raise JobFailure("appcontainer_attribute_failed")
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
        raise JobFailure("appcontainer_token_unavailable")
    try:
        result, size = W.DWORD(), W.DWORD()
        if (not security.GetTokenInformation(token, 29, C.byref(result),
                                             C.sizeof(result), C.byref(size))
                or result.value != 1):
            raise JobFailure("appcontainer_token_not_isolated")

        def query(info_class):
            size = W.DWORD()
            security.GetTokenInformation(token, info_class, None, 0, C.byref(size))
            if not 0 < size.value <= 1024 * 1024:
                raise JobFailure("appcontainer_token_info_unavailable")
            data = C.create_string_buffer(size.value)
            if not security.GetTokenInformation(token, info_class, data, size.value, C.byref(size)):
                raise JobFailure("appcontainer_token_info_unavailable")
            return data

        # TOKEN_GROUPS (TokenCapabilities): first DWORD is GroupCount.
        capability_data = query(30)
        if W.DWORD.from_buffer(capability_data).value != 0:
            raise JobFailure("unexpected_appcontainer_capability")
        # TOKEN_APPCONTAINER_INFORMATION contains a PSID.
        identity_data = query(31)
        actual = C.c_void_p.from_buffer(identity_data)
        if not actual.value or not security.EqualSid(actual, sid):
            raise JobFailure("appcontainer_identity_mismatch")
    finally:
        api.CloseHandle(token)


def _limits(memory_bytes, timeout_ms):
    if (type(memory_bytes) is not int or not 1 <= memory_bytes <= C.c_size_t(-1).value
            or type(timeout_ms) is not int or not 1 <= timeout_ms < 0xffffffff):
        raise ValueError("positive explicit job budgets required")
    result = _Extended()
    result.BasicLimitInformation.LimitFlags = 0x8 | 0x100 | 0x200 | 0x2000
    result.BasicLimitInformation.ActiveProcessLimit = 1
    result.ProcessMemoryLimit = result.JobMemoryLimit = memory_bytes
    return result


def _api():
    if sys.platform != "win32":
        raise JobFailure("Windows Job Object unavailable")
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


def run_job(executable, arguments, *, cwd, memory_bytes, timeout_ms, appcontainer_profile=None,
            fresh_environment=False, process_limit=1):
    """Synchronous developer probe; returns only after observed process exit.

    Failure to assign the job never resumes the process. A driver that
    cannot drain termination may block; no success or early release then.
    """
    limits = _limits(memory_bytes, timeout_ms)
    if (type(process_limit) is not int or not 1 <= process_limit <= 24
            or (appcontainer_profile is not None and process_limit != 1)):
        raise ValueError("invalid_job_process_limit")
    limits.BasicLimitInformation.ActiveProcessLimit = process_limit
    exe, root = Path(executable), Path(cwd)
    if (not exe.is_absolute() or not exe.is_file() or not root.is_absolute()
            or not root.is_dir() or exe.suffix.casefold() != ".exe"):
        raise ValueError("explicit Windows executable and working directory required")
    args = tuple(arguments)
    if any(not isinstance(arg, str) or "\0" in arg for arg in args):
        raise ValueError("invalid arguments")
    if appcontainer_profile is not None:
        _profile_name(appcontainer_profile)
    api = _api()
    job = api.CreateJobObjectW(None, None)
    if not job:
        raise JobFailure("job_create_failed")
    process = _Process()
    assigned = finished = False
    try:
        if not api.SetInformationJobObject(job, 9, C.byref(limits), C.sizeof(limits)):
            raise JobFailure("job_limits_failed")
        cmd = C.create_unicode_buffer(subprocess.list2cmdline([str(exe), *args]))
        # CREATE_SUSPENDED | CREATE_NO_WINDOW, no inherited handles.
        if appcontainer_profile is None:
            startup = _Startup()
            startup.cb = C.sizeof(startup)
            env = _minimal_environment(root, os.environ.get("SystemRoot")) if fresh_environment else None
            flags = 0x08000404 if fresh_environment else 0x08000004
            pointer = C.cast(env, C.c_void_p) if env is not None else None
            if not api.CreateProcessW(str(exe), cmd, None, None, False, flags,
                                      pointer, str(root), C.byref(startup), C.byref(process)):
                raise JobFailure("process_create_failed")
        else:
            # EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT.
            # Never fall back to the unrestricted launch if any step fails.
            with _appcontainer(api, appcontainer_profile) as (startup, sid):
                env = _minimal_environment(root, os.environ.get("SystemRoot"))
                if not api.CreateProcessW(str(exe), cmd, None, None, False, 0x08080404,
                        C.cast(env, C.c_void_p), str(root),
                        C.cast(C.byref(startup), C.POINTER(_Startup)), C.byref(process)):
                    raise JobFailure(f"appcontainer_process_create_failed:{C.get_last_error()}")
                _verify_appcontainer(api, process.hProcess, sid)
        if not api.AssignProcessToJobObject(job, process.hProcess):
            raise JobFailure("job_assignment_failed")
        assigned = True
        if api.ResumeThread(process.hThread) != 1:
            raise JobFailure("process_resume_failed")
        result = api.WaitForSingleObject(process.hProcess, timeout_ms)
        if result == 258:
            raise JobFailure("job_timeout")
        if result != 0:
            raise JobFailure("job_wait_failed")
        finished = True
        exit_code = W.DWORD()
        if not api.GetExitCodeProcess(process.hProcess, C.byref(exit_code)):
            raise JobFailure("process_exit_unavailable")
        return exit_code.value
    finally:
        if process.hProcess and not finished:
            if assigned:
                stopped = api.TerminateJobObject(job, 1)
            else:
                stopped = api.TerminateProcess(process.hProcess, 1)
            if not stopped:
                # Closing the job also requests kill-on-close for assigned
                # processes. Do not report successful containment on failure.
                if assigned:
                    api.CloseHandle(job)
                    job = None
                else:
                    api.TerminateProcess(process.hProcess, 1)
            drained = api.WaitForSingleObject(process.hProcess, 0xffffffff)
            if drained != 0:
                # No acceptance; fail loudly rather than claim process exit.
                if process.hThread:
                    api.CloseHandle(process.hThread)
                api.CloseHandle(process.hProcess)
                if job:
                    api.CloseHandle(job)
                raise JobFailure("process_exit_not_confirmed")
        if process.hThread:
            api.CloseHandle(process.hThread)
        if process.hProcess:
            api.CloseHandle(process.hProcess)
        if job:
            api.CloseHandle(job)
