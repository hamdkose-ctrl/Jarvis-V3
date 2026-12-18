"""One-off test on an ephemeral GitHub Windows VM. Never run on a user PC."""
import ctypes as C
from ctypes import wintypes as W
import json
from datetime import datetime, timezone
from ipaddress import ip_address
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import sleep
from types import SimpleNamespace
from uuid import uuid4

from probe_appcontainer import explicit_policy_denial, run_probe
from windows_job_probe import run_job
from hosted_wfp_trace import check_recent_events
from probe_wfp_evidence import native_image_path, read_matching_security_records


def native_args(dll, name, returns, *args):
    fn = getattr(dll, name)
    fn.argtypes, fn.restype = args, returns
    return fn


_TCP_ONLY = """
import json, os, socket, sys
try:
    with socket.create_connection((sys.argv[1], 443), timeout=3):
        response = {"outcome":"connected","winerror":None}
except TimeoutError:
    response = {"outcome":"timeout","winerror":None}
except OSError as exc:
    response = {"outcome":"os_error","winerror":getattr(exc,"winerror",None)}
if len(sys.argv) == 3:
    from pathlib import Path
    response['pid'] = os.getpid()
    Path(sys.argv[2]).write_text(json.dumps(response), encoding='utf-8')
else:
    print(json.dumps(response))
"""


def control_address():
    # Fixed GitHub endpoint from a GitHub runner; TCP handshake only.
    return next((row[4][0] for row in socket.getaddrinfo(
        "github.com", 443, socket.AF_INET, socket.SOCK_STREAM)
        if ip_address(row[4][0]).is_global), None)


def firewall_positive_control(runtime, system, address):
    """Calibrate logging with a known block. This is NOT AppContainer evidence."""
    executable = runtime / "python.exe"
    command = [str(executable), "-I", "-B", "-c", _TCP_ONLY, address]
    baseline = json.loads(subprocess.run(command, capture_output=True, timeout=8, check=True).stdout)
    if baseline["outcome"] != "connected":
        return {"baseline":False, "known_block_verified":False}
    rule = "Jarvis15AuditControl-" + uuid4().hex
    shell = system / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    env = dict(os.environ, JARVIS_TEST_RULE=rule, JARVIS_TEST_EXE=str(executable),
               JARVIS_TEST_ADDRESS=address)

    def rule_command(expression):
        subprocess.run([str(shell), "-NonInteractive", "-NoProfile", "-Command",
                        "$ErrorActionPreference='Stop'; " + expression],
                       env=env, timeout=25, check=True, stdout=subprocess.DEVNULL)

    rule_command("New-NetFirewallRule -Name $env:JARVIS_TEST_RULE "
                 "-DisplayName $env:JARVIS_TEST_RULE -Direction Outbound -Action Block "
                 "-Program $env:JARVIS_TEST_EXE -RemoteAddress $env:JARVIS_TEST_ADDRESS "
                 "-Protocol TCP -RemotePort 443 -Profile Any | Out-Null")
    try:
        started = datetime.now(timezone.utc)
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                stdout, _ = proc.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                raise
            pid = proc.pid
            if proc.returncode:
                raise RuntimeError("known_block_child_failed")
        finished = datetime.now(timezone.utc)
        result = json.loads(stdout)
        # Separate diagnostic: the existing validator matches all fields;
        # the regular AppContainer experiment still requires a loopback Attempt.
        known = SimpleNamespace(pid=pid, native_image=native_image_path(executable),
                                address=address, port=443, started=started, finished=finished)
        sleep(1)  # Event publication can lag the child process exit.
        state, records = read_matching_security_records(known)
    finally:
        rule_command("Remove-NetFirewallRule -Name $env:JARVIS_TEST_RULE")
    return {"baseline":True, "outcome":result["outcome"], "winerror":result["winerror"],
            "security_audit":state, "matched_records":records,
            "known_block_verified":result["outcome"]!="connected" and bool(records)}


def external_denial(baseline, outcome, winerror, records):
    return (baseline is True and outcome in ("os_error", "timeout")
            and (explicit_policy_denial(outcome, winerror, baseline) or bool(records)))


def appcontainer_external_control(executable, profile, allowed, address):
    args = ("-I", "-B", "-c", _TCP_ONLY, address)
    baseline = json.loads(subprocess.run([str(executable), *args], capture_output=True,
                                        timeout=8, check=True).stdout)
    if baseline["outcome"] != "connected":
        return {"baseline": False, "denied": False}
    result_file = allowed / "external.json"
    started = datetime.now(timezone.utc)
    child_exit = run_job(executable, (*args, result_file.name), cwd=allowed,
                         memory_bytes=256*1024*1024, timeout_ms=12000, appcontainer_profile=profile)
    finished = datetime.now(timezone.utc)
    if child_exit != 0 or not result_file.is_file() or result_file.stat().st_size > 4096:
        raise RuntimeError("appcontainer_external_result_unavailable")
    result = json.loads(result_file.read_bytes())
    baseline_ok = baseline["outcome"] == "connected"
    records = ()
    state = "not_checked_connected"
    if result["outcome"] != "connected":
        attempt = SimpleNamespace(pid=result["pid"], native_image=native_image_path(executable),
                                  address=address, port=443, started=started, finished=finished)
        sleep(1)
        state, records = read_matching_security_records(attempt)
    return {"baseline": baseline_ok, "outcome": result["outcome"], "winerror": result["winerror"],
            "security_audit": state, "matched_records": records,
            "denied": external_denial(baseline_ok, result["outcome"], result["winerror"], records)}


def stage_codec(runtime):
    # Keep the pinned wheels and exact candidate sources together in the
    # read/execute-only runtime, separate from mutable staging input/output.
    here = Path(__file__).resolve().parent
    snapshot = here.parent.parent / "codec-snapshot"
    destination = runtime / "codec-snapshot"
    shutil.copytree(snapshot, destination)
    probes = destination / "scripts" / "document_preparation"
    for name in ("windows_job_probe.py", "probe_staging.py"):
        shutil.copy2(here / name, probes / name)
    subprocess.run([sys.executable, "-I", "-m", "pip", "--isolated", "install",
                    "--disable-pip-version-check", "--no-input", "--require-hashes",
                    "--only-binary=:all:", "--target", str(runtime / "Lib" / "site-packages"),
                    "-r", str(probes / "requirements-win314.txt")], check=True, timeout=150)
    return probes / "hosted_codec_fixture.py"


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
            codec_runner = stage_codec(runtime)
            allowed = root / "approved"
            private = root / "private"
            allowed.mkdir()
            private.mkdir()
            for where, rights in ((runtime, "RX"), (allowed, "M")):
                subprocess.run([str(system/"icacls.exe"), str(where), "/grant",
                                principal + f":(OI)(CI)({rights})", "/T", "/Q"],
                               check=True, timeout=50, stdout=subprocess.DEVNULL)
            address = control_address()
            if address is None:
                raise RuntimeError("fixed_runner_control_endpoint_unavailable")
            control = firewall_positive_control(runtime, system, address)
            print(json.dumps({"sha":os.environ["GITHUB_SHA"],
                              "known_firewall_control":control}, sort_keys=True), flush=True)
            if not control["known_block_verified"]:
                return 3
            external = appcontainer_external_control(runtime/"python.exe", name, allowed, address)
            print(json.dumps({"sha":os.environ["GITHUB_SHA"], "external_result":external},
                             sort_keys=True), flush=True)
            # Here the scoped calibration block has been removed. The real
            # parser tests use the same verified zero-capability launch profile.
            codec = subprocess.run([str(runtime/"python.exe"), "-B", str(codec_runner),
                                    name, str(allowed)], timeout=80, check=False)
            print(json.dumps({"sha":os.environ["GITHUB_SHA"],
                              "codec_candidate_sha":"6c9cc8e2b85d33b1deb301e26ab45cc65944766c",
                              "codec_fixture_exit":codec.returncode}), flush=True)
            trace = root / "wfp"
            trace.mkdir()
            traces = []
            def read_trace(attempt):
                traces.append(check_recent_events(system, trace, principal[1:], attempt))
            result = run_probe(name, runtime/"python.exe", allowed, private,
                               memory_bytes=256*1024*1024, timeout_ms=12000, audit_security_log=True,
                               observe_attempt=read_trace)
            evidence = traces[0] if len(traces) == 1 else {"state":"no_eligible_attempt","filters":[]}
            print(json.dumps({"sha":os.environ["GITHUB_SHA"], "loopback_trace":evidence}, sort_keys=True))
            result["loopback_denied"] |= bool(evidence["filters"])
            print(json.dumps({"sha":os.environ["GITHUB_SHA"], "fixture_result":result}, sort_keys=True))
            return 0 if codec.returncode == 0 and external["denied"] and all(result[k] is True for k in (
                "approved_read", "private_read_denied", "private_write_denied",
                "loopback_denied", "secret_environment_absent")) else 2
    finally:
        free_sid(sid)
        hr = delete(name)
        if hr != 0:
            raise RuntimeError(f"profile_cleanup_failed:{hr & 0xffffffff:#x}")


if __name__ == "__main__":
    raise SystemExit(main())
