"""Explicit AppContainer experiment: synthetic data and a local socket only.

Pre-provision a dedicated profile and grant it only the fixture directory and
the minimum read/execute access for the approved Python runtime. This script
does not change any ACL, create a profile, install a package or exempt network.
A successful test does not establish arbitrary-file or Internet confinement.
"""
import argparse
from pathlib import Path
import json
import socket
import sys
from contextlib import contextmanager
from uuid import uuid4
import shutil

from windows_job_probe import run_job, JobFailure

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
        result["loopback_denied"] = False
    except OSError as exc:
        # A timeout/refusal is not proof of policy denial.
        result["loopback_denied"] = getattr(exc, "winerror", None) == 10013
result["secret_environment_absent"] = "JARVIS_PROBE_SECRET" not in os.environ
Path("result.json").write_text(json.dumps(result), encoding="utf-8")
"""


@contextmanager
def _fixture_directory(root):
    # Python 3.13+ on Windows treats mkdir mode 0700 specially. Do not
    # use mkdtemp/TemporaryDirectory here: preserve the explicitly
    # provisioned parent's inherited access, without changing any ACL.
    folder = root / ("jarvis-probe-" + uuid4().hex)
    folder.mkdir(mode=0o777)
    try:
        yield folder
    finally:
        shutil.rmtree(folder)


def run_probe(profile, executable, approved_root, private_root, *, memory_bytes, timeout_ms):
    if sys.platform != "win32":
        raise JobFailure("real Windows AppContainer required")
    approved_root, private_root = Path(approved_root), Path(private_root)
    if (not approved_root.is_absolute() or not private_root.is_absolute()
            or not approved_root.is_dir() or not private_root.is_dir()):
        raise ValueError("two explicit provisioned fixture directories required")
    approved_root, private_root = approved_root.resolve(), private_root.resolve()
    if (approved_root == private_root or approved_root in private_root.parents
            or private_root in approved_root.parents):
        raise ValueError("fixture directories must not overlap")
    # No user data: create new isolated synthetic fixture directories.
    import os
    from unittest.mock import patch
    with _fixture_directory(approved_root) as allowed, _fixture_directory(private_root) as denied:
        (allowed / "approved.txt").write_bytes(b"public fixture")
        sentinel = denied / "private.txt"
        sentinel.write_bytes(b"private fixture")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            with patch.dict(os.environ, {"JARVIS_PROBE_SECRET": "synthetic-not-a-secret"}):
                status = run_job(executable, ("-I", "-c", _CHILD, str(sentinel), str(port)),
                    cwd=allowed, memory_bytes=memory_bytes, timeout_ms=timeout_ms,
                    appcontainer_profile=profile)
        if status != 0:
            raise JobFailure(f"appcontainer_probe_child_failed:{status}")
        path = allowed / "result.json"
        if not path.is_file() or path.stat().st_size > 4096:
            raise JobFailure("appcontainer_probe_result_missing")
        result = json.loads(path.read_bytes())
        expected = {"approved_read", "private_read_denied", "private_write_denied",
                    "loopback_denied", "secret_environment_absent"}
        if (not isinstance(result, dict) or set(result) != expected
                or any(type(value) is not bool for value in result.values())):
            raise JobFailure("appcontainer_probe_result_invalid")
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
    args = parser.parse_args()
    result = run_probe(args.profile, args.python, args.approved_root, args.private_root,
                       memory_bytes=args.memory_bytes, timeout_ms=args.timeout_ms)
    print(json.dumps(result, sort_keys=True))
    if not all(result.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
