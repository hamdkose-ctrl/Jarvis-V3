"""Developer-only Windows process resource containment experiment.

Not a security sandbox: no network denial, token reduction or filesystem ACL
boundary. Do not pass untrusted documents before those boundaries exist.
One suspended process, assigned before resume; no child process permitted.
No shell, automatic install, or runtime/Scheduler registration.
"""
import ctypes as C
from ctypes import wintypes as W
from pathlib import Path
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
    bind("AssignProcessToJobObject", W.BOOL, W.HANDLE, W.HANDLE)
    bind("ResumeThread", W.DWORD, W.HANDLE)
    bind("WaitForSingleObject", W.DWORD, W.HANDLE, W.DWORD)
    bind("GetExitCodeProcess", W.BOOL, W.HANDLE, C.POINTER(W.DWORD))
    bind("TerminateProcess", W.BOOL, W.HANDLE, W.UINT)
    bind("TerminateJobObject", W.BOOL, W.HANDLE, W.UINT)
    bind("CloseHandle", W.BOOL, W.HANDLE)
    return api


def run_job(executable, arguments, *, cwd, memory_bytes, timeout_ms):
    """Synchronous developer probe; returns only after observed process exit.

    Failure to assign the job never resumes the process. A driver that
    cannot drain termination may block; no success or early release then.
    """
    limits = _limits(memory_bytes, timeout_ms)
    exe, root = Path(executable), Path(cwd)
    if (not exe.is_absolute() or not exe.is_file() or not root.is_absolute()
            or not root.is_dir() or exe.suffix.casefold() != ".exe"):
        raise ValueError("explicit Windows executable and working directory required")
    args = tuple(arguments)
    if any(not isinstance(arg, str) or "\0" in arg for arg in args):
        raise ValueError("invalid arguments")
    api = _api()
    job = api.CreateJobObjectW(None, None)
    if not job:
        raise JobFailure("job_create_failed")
    process = _Process()
    assigned = finished = False
    try:
        if not api.SetInformationJobObject(job, 9, C.byref(limits), C.sizeof(limits)):
            raise JobFailure("job_limits_failed")
        startup = _Startup()
        startup.cb = C.sizeof(startup)
        cmd = C.create_unicode_buffer(subprocess.list2cmdline([str(exe), *args]))
        # CREATE_SUSPENDED | CREATE_NO_WINDOW, no inherited handles.
        if not api.CreateProcessW(str(exe), cmd, None, None, False, 0x08000004,
                                  None, str(root), C.byref(startup), C.byref(process)):
            raise JobFailure("process_create_failed")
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
