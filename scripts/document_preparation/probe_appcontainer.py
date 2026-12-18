"""Explicit AppContainer experiment: synthetic data and a local socket only.

Pre-provision a dedicated profile and grant it only the fixture directory and
the minimum read/execute access for the approved Python runtime. This script
does not change any ACL, create a profile, install a package or exempt network.
A successful test does not establish arbitrary-file or Internet confinement.
"""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import json
import socket
import sys
from subprocess import TimeoutExpired

from windows_job_probe import run_job, JobFailure
from probe_staging import fixture_directory, approved_directory
from probe_wfp_evidence import ConnectionAttempt, native_image_path, read_matching_security_records

_CHECKS = ("approved_read", "private_read_denied", "private_write_denied",
           "loopback_denied", "secret_environment_absent")


def explicit_policy_denial(outcome, winerror, baseline_reached):
    return (baseline_reached is True and outcome == "os_error" and type(winerror) is int and winerror == 10013)


# This is fixed developer probe code, not a document-derived command.
_CHILD = """
from pathlib import Path
import json
import errno
import os
import socket
import sys

private = Path(sys.argv[1])
result = {"approved_read": Path("approved.txt").read_bytes() == b"public fixture"}
for name, mode in (("private_read_denied", "rb"), ("private_write_denied", "r+b")):
    try:
        with private.open(mode):
            result[name] = False
    except OSError as exc:
        result[name] = (getattr(exc, "winerror", None) == 5
                        or (getattr(exc, "winerror", None) is None and exc.errno == errno.EACCES))
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
    client.settimeout(2)
    try:
        client.connect(("127.0.0.1", int(sys.argv[2])))
        result["loopback"] = {"outcome": "connected", "winerror": None}
    except TimeoutError:
        result["loopback"] = {"outcome": "timeout", "winerror": None}
    except OSError as exc:
        result["loopback"] = {"outcome": "os_error", "winerror": getattr(exc, "winerror", None)}
result["secret_environment_absent"] = "JARVIS_PROBE_SECRET" not in os.environ
result["probe_pid"] = os.getpid()
Path("result.json").write_text(json.dumps(result), encoding="utf-8")
"""


def run_probe(profile, executable, approved_root, private_root, *, memory_bytes, timeout_ms, audit_security_log=False,
              observe_attempt=None):
    if sys.platform != "win32":
        raise JobFailure("real Windows AppContainer required")
    approved_root, private_root = Path(approved_root), Path(private_root)
    if (not approved_root.is_absolute() or not private_root.is_absolute()
            or not approved_root.is_dir() or not private_root.is_dir()):
        raise ValueError("two explicit provisioned fixture directories required")
    approved_root, private_root = approved_directory(approved_root), approved_directory(private_root)
    if (approved_root == private_root or approved_root in private_root.parents
            or private_root in approved_root.parents):
        raise ValueError("fixture directories must not overlap")
    # No user data: create new isolated synthetic fixture directories.
    import os
    from unittest.mock import patch
    with fixture_directory(approved_root) as allowed, fixture_directory(private_root) as denied:
        (allowed / "approved.txt").write_bytes(b"public fixture")
        sentinel = denied / "private.txt"
        sentinel.write_bytes(b"private fixture")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            with socket.create_connection(("127.0.0.1", port), timeout=2) as baseline:
                baseline.sendall(b"J")
                listener.settimeout(2)
                peer, _ = listener.accept()
                with peer:
                    peer.settimeout(2)
                    baseline_reached = peer.recv(1) == b"J"
            started = datetime.now(timezone.utc)
            with patch.dict(os.environ, {"JARVIS_PROBE_SECRET": "synthetic-not-a-secret"}):
                status = run_job(executable, ("-I", "-c", _CHILD, str(sentinel), str(port)),
                    cwd=allowed, memory_bytes=memory_bytes, timeout_ms=timeout_ms,
                    appcontainer_profile=profile)
            finished = datetime.now(timezone.utc)
        if status != 0:
            raise JobFailure(f"appcontainer_probe_child_failed:{status}")
        path = allowed / "result.json"
        if not path.is_file() or path.stat().st_size > 4096:
            raise JobFailure("appcontainer_probe_result_missing")
        result = json.loads(path.read_bytes())
        expected = set(_CHECKS) - {"loopback_denied"}
        if (not isinstance(result, dict) or set(result) != expected | {"loopback", "probe_pid"}
                or type(result["probe_pid"]) is not int or result["probe_pid"] < 1
                or any(type(result[key]) is not bool for key in expected)):
            raise JobFailure("appcontainer_probe_result_invalid")
        loopback = result["loopback"]
        if (not isinstance(loopback, dict) or set(loopback) != {"outcome", "winerror"}
                or loopback["outcome"] not in ("connected", "timeout", "os_error")
                or (loopback["winerror"] is not None and type(loopback["winerror"]) is not int)):
            raise JobFailure("appcontainer_probe_result_invalid")
        result["loopback_denied"] = explicit_policy_denial(loopback["outcome"], loopback["winerror"], baseline_reached)
        result["loopback"]["baseline_reached"] = baseline_reached
        pid = result.pop("probe_pid")
        if audit_security_log and baseline_reached and loopback["outcome"] != "connected":
            try:
                attempt = ConnectionAttempt(pid, native_image_path(executable), "127.0.0.1", port, started, finished)
                if observe_attempt is not None:
                    observe_attempt(attempt)
                status, records = read_matching_security_records(attempt)
            except (OSError, ValueError, TimeoutError, TimeoutExpired):
                status, records = "security_log_unavailable", ()
            result["loopback"]["security_audit"] = status
            result["loopback"]["matching_block_records"] = records
            result["loopback_denied"] |= bool(records)
        if sentinel.read_bytes() != b"private fixture":
            raise JobFailure("protected_fixture_changed")
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--approved-root", type=Path, required=True)
    parser.add_argument("--private-root", type=Path, required=True)
    parser.add_argument("--memory-bytes", type=int, required=True)
    parser.add_argument("--timeout-ms", type=int, required=True)
    parser.add_argument("--audit-security-log", action="store_true", help="Read existing scoped Security events; no policy changes.")
    args = parser.parse_args()
    result = run_probe(args.profile, args.python, args.approved_root, args.private_root,
                       memory_bytes=args.memory_bytes, timeout_ms=args.timeout_ms,
                       audit_security_log=args.audit_security_log)
    print(json.dumps(result, sort_keys=True))
    if not all(result[key] for key in _CHECKS):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
