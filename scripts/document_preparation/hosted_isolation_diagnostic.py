"""One-off test on an ephemeral GitHub Windows VM. Never run on a user PC."""
import ctypes as C
from ctypes import wintypes as W
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from probe_appcontainer import run_probe


def native_args(dll, name, returns, *args):
    fn = getattr(dll, name)
    fn.argtypes, fn.restype = args, returns
    return fn


def main():
    if (sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
            or os.environ.get("GITHUB_REPOSITORY") != "hamdkose-ctrl/Jarvis-V3"
            or os.environ.get("GITHUB_REF") != "refs/heads/codex/stage15-hosted-isolation-evidence"):
        raise SystemExit("This diagnostic requires the dedicated ephemeral Windows runner.")
    native = C.WinDLL("userenv", use_last_error=True)
    adv = C.WinDLL("advapi32", use_last_error=True)
    kernel = C.WinDLL("kernel32", use_last_error=True)
    create = native_args(native, "CreateAppContainerProfile", C.c_long,
                         W.LPCWSTR, W.LPCWSTR, W.LPCWSTR, C.c_void_p, W.DWORD, C.POINTER(C.c_void_p))
    delete = native_args(native, "DeleteAppContainerProfile", C.c_long, W.LPCWSTR)
    convert = native_args(adv, "ConvertSidToStringSidW", W.BOOL, C.c_void_p, C.POINTER(W.LPWSTR))
    free_sid = native_args(adv, "FreeSid", C.c_void_p, C.c_void_p)
    local_free = native_args(kernel, "LocalFree", C.c_void_p, C.c_void_p)
    system = Path(os.environ["SystemRoot"]) / "System32"
    name = "JarvisStage15Proof-" + uuid4().hex
    sid = C.c_void_p()
    hr = create(name, name, "Temporary synthetic Jarvis test", None, 0, C.byref(sid))
    if hr != 0 or not sid:
        raise RuntimeError(f"profile_create_failed:{hr & 0xffffffff:#x}")
    try:
        sid_text = W.LPWSTR()
        if not convert(sid, C.byref(sid_text)):
            raise C.WinError(C.get_last_error())
        try:
            principal = "*" + sid_text.value
        finally:
            local_free(C.cast(sid_text, C.c_void_p))
        # Audit blocked connections on this disposable VM. Do not change firewall
        # rules, capabilities, connectivity exemptions, or success auditing.
        for subcategory in ("{0CCE9226-69AE-11D9-BED3-505054503030}",
                            "{0CCE9225-69AE-11D9-BED3-505054503030}"):
            subprocess.run([str(system/"auditpol.exe"), "/set",
                            "/subcategory:" + subcategory, "/failure:enable"],
                           check=True, timeout=12)
            subprocess.run([str(system/"auditpol.exe"), "/get",
                            "/subcategory:" + subcategory, "/r"],
                           check=True, timeout=12)
        with TemporaryDirectory(prefix="Jarvis15Hosted-", dir=os.environ["RUNNER_TEMP"]) as temp:
            root = Path(temp)
            runtime = root / "runtime"
            shutil.copytree(Path(sys.base_prefix), runtime,
                            ignore=shutil.ignore_patterns("site-packages", "__pycache__", "test"))
            allowed = root / "approved"
            private = root / "private"
            allowed.mkdir()
            private.mkdir()
            for where, rights in ((runtime, "RX"), (allowed, "M")):
                subprocess.run([str(system/"icacls.exe"), str(where), "/grant",
                                principal + f":(OI)(CI)({rights})", "/T", "/Q"],
                               check=True, timeout=50, stdout=subprocess.DEVNULL)
            result = run_probe(name, runtime/"python.exe", allowed, private,
                               memory_bytes=256*1024*1024, timeout_ms=12000, audit_security_log=True)
            print(json.dumps({"sha":os.environ["GITHUB_SHA"], "fixture_result":result}, sort_keys=True))
            return 0 if all(result[k] is True for k in (
                "approved_read", "private_read_denied", "private_write_denied",
                "loopback_denied", "secret_environment_absent")) else 2
    finally:
        free_sid(sid)
        hr = delete(name)
        if hr != 0:
            raise RuntimeError(f"profile_cleanup_failed:{hr & 0xffffffff:#x}")


if __name__ == "__main__":
    raise SystemExit(main())
