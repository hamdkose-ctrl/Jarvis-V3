"""Independent physical PC acceptance, manual or explicitly enabled auto mode."""

import argparse
import ctypes
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ORIGIN = "https://github.com/hamdkose-ctrl/Jarvis-V3.git"
STAGES = ("runtime", "checkout", "uv_version", "lock_check", "locked_sync",
          "tests", "final_checkout", "cleanup")
# The trusted bootstrap cannot start the requested process before job assignment.
BOOTSTRAP = (
    "import sys,subprocess;"
    "sys.exit(subprocess.call(sys.argv[1:],stdin=subprocess.DEVNULL)"
    " if sys.stdin.buffer.read(1)==b'1' else 1)"
)


class WatcherError(Exception):
    def __init__(self, code, exit_code=1):
        super().__init__(code)
        self.code, self.exit_code = code, exit_code


def now():
    return datetime.now(timezone.utc).isoformat()


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as file:
            json.dump(value, file, ensure_ascii=True)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read_request(path):
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict) or set(value) != {"branch", "sha", "request_id"}:
        raise WatcherError("invalid_request")
    if (not all(isinstance(v, str) for v in value.values())
            or not re.fullmatch(r"[0-9a-f]{40}", value["sha"])
            or not re.fullmatch(r"[0-9a-f]{32}", value["request_id"])
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}", value["branch"])
            or ".." in value["branch"] or "//" in value["branch"]
            or value["branch"].endswith(("/", ".", ".lock"))):
        raise WatcherError("invalid_request")
    return value


@contextmanager
def exclusive(root):
    import msvcrt

    with (root / "watcher.lock").open("a+b") as file:
        file.seek(0)
        try:
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise WatcherError("watcher_busy", 2) from None
        yield


def job_command(args, cwd, env, timeout):
    """Windows job kill-on-close includes descendants; never run unassigned."""
    from ctypes import wintypes as w

    class BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong),
            ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", w.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", w.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", w.DWORD),
            ("SchedulingClass", w.DWORD),
        ]

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BasicLimits), ("IoInfo", IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
    k.CreateJobObjectW.restype = w.HANDLE
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    k.SetInformationJobObject.restype = w.BOOL
    k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    k.OpenProcess.restype = w.HANDLE
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    k.AssignProcessToJobObject.restype = w.BOOL
    k.CloseHandle.argtypes = [w.HANDLE]
    k.CloseHandle.restype = w.BOOL
    job = k.CreateJobObjectW(None, None)
    if not job:
        raise WatcherError("job_create_failed")
    process = None
    assigned = False
    try:
        limits = ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
        if not k.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise WatcherError("job_limits_failed")
        process = subprocess.Popen([sys.executable, "-I", "-S", "-c", BOOTSTRAP, *args],
                                   cwd=cwd, env=env, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        handle = k.OpenProcess(0x0100 | 0x0001, False, process.pid)
        if not handle:
            raise WatcherError("job_process_open_failed")
        try:
            if not k.AssignProcessToJobObject(job, handle):
                raise WatcherError("job_assignment_failed")
            assigned = True
        finally:
            k.CloseHandle(handle)
        try:
            stdout, _ = process.communicate(b"1", timeout=timeout)
        except subprocess.TimeoutExpired:
            raise WatcherError("process_tree_timeout", 124) from None
        return process.returncode, stdout.decode("utf-8", errors="strict")
    finally:
        # Job handle stays only in watcher; closing it also kills leaked children.
        k.CloseHandle(job)
        if process is not None:
            if not assigned and process.poll() is None:
                process.kill()
            process.communicate(timeout=15)


def git(args, cwd, env, timeout=60):
    code, output = job_command(["git.exe", "-c", "core.hooksPath=NUL", *args],
                               cwd, env, timeout)
    if code != 0:
        raise WatcherError("git_operation_failed")
    return output.strip()


def check_remote(branch, sha, cwd, env):
    result = git(["ls-remote", "--exit-code", ORIGIN, "refs/heads/" + branch], cwd, env)
    if result != sha + "\trefs/heads/" + branch:
        raise WatcherError("approved_sha_not_current")


def accept_report(report, sha, observed_exit):
    """Validate the independent envelope, not the suite's semantic policy."""
    if not isinstance(report, dict):
        return False
    validation = report.get("validation")
    tests = report.get("tests")
    stages = report.get("stages")
    runtime = report.get("runtime")
    if not all(isinstance(item, dict) for item in (validation, tests, runtime)):
        return False
    if not isinstance(stages, list):
        return False
    discovered, skipped = tests.get("discovered"), tests.get("skipped")
    if (not isinstance(discovered, list) or not isinstance(skipped, list)
            or not all(isinstance(item, str) and item for item in discovered + skipped)):
        return False
    failure_counts = ("failures", "errors", "expected_failures", "unexpected_successes")
    return (type(observed_exit) is int and observed_exit == 0
            and type(report.get("schema_version")) is int and report["schema_version"] == 1
            and report.get("sha") == sha
            and type(validation.get("exit_code")) is int and validation["exit_code"] == observed_exit
            and type(validation.get("test_exit_code")) is int and validation["test_exit_code"] == 0
            and tests.get("successful") is True and "policy_error" in tests
            and tests["policy_error"] is None and type(tests.get("ran")) is int
            and len(set(discovered)) == len(discovered) == tests["ran"]
            and len(set(skipped)) == len(skipped) < tests["ran"]
            and set(skipped).issubset(discovered)
            and all(type(tests.get(key)) is int and tests[key] == 0 for key in failure_counts)
            and runtime.get("platform") == "win32" and runtime.get("implementation") == "cpython"
            and runtime.get("bits") == 64 and runtime.get("free_threaded") is False
            and isinstance(runtime.get("version"), list) and len(runtime["version"]) == 3
            and all(type(part) is int and part >= 0 for part in runtime["version"])
            and isinstance(runtime.get("sqlite"), str) and bool(runtime["sqlite"])
            and report.get("installed_runtime") == runtime
            and isinstance(report.get("uv_version"), str) and bool(report["uv_version"])
            and type(report.get("duration_ms")) is int and report["duration_ms"] >= 0
            and all(isinstance(s, dict) and s.get("status") == "ok" for s in stages)
            and tuple(s.get("name") for s in stages) == STAGES)


def completed_request_exit(previous, request):
    """A terminal record is reusable only for the identical authorized request."""
    if (not isinstance(previous, dict) or previous.get("source") != "physical_pc_watcher"
            or type(previous.get("schema_version")) is not int or previous["schema_version"] != 1
            or any(previous.get(key) != request[key] for key in ("sha", "branch", "request_id"))
            or not isinstance(previous.get("finished_at"), str)
            or not previous["finished_at"]):
        return None
    validation = previous.get("validation")
    if not isinstance(validation, dict) or type(validation.get("exit_code")) is not int:
        return None
    code = validation["exit_code"]
    if previous.get("status") == "passed" and accept_report(
            validation.get("report"), request["sha"], code):
        return 0
    if previous.get("status") == "failed" and code != 0:
        return code
    return None


def run(root, uv, offline):
    request_path = root / "request.json"
    request = read_request(request_path)
    sha, branch = request["sha"], request["branch"]
    report_path = root / "reports" / (sha + ".json")
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("GIT_", "PYTHON", "UV_", "GH_", "GITHUB_")) and k.upper() != "VIRTUAL_ENV"}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "Never"
    if report_path.exists():
        try:
            previous = json.loads(report_path.read_text(encoding="utf-8"))
        except (ValueError, UnicodeError):
            previous = None
        previous_exit = completed_request_exit(previous, request)
        if previous_exit is not None:
            # Report a cached terminal record explicitly, never a new test.
            if previous_exit == 0:
                check_remote(branch, sha, root, env)
                if read_request(request_path) != request:
                    raise WatcherError("approval_changed")
            print(json.dumps({"sha": sha, "status": "already_completed",
                              "previous_exit_code": previous_exit}, ensure_ascii=True))
            return previous_exit
    started = time.monotonic()
    report = {"schema_version": 1, "source": "physical_pc_watcher",
              "sha": sha, "branch": branch, "request_id": request["request_id"],
              "attempt_id": uuid.uuid4().hex, "started_at": now(), "status": "running",
              "validation": {"exit_code": None}}
    atomic_json(report_path, report)
    exit_code = 1
    stage = "remote"
    try:
        check_remote(branch, sha, root, env)
        stage = "checkout"
        with tempfile.TemporaryDirectory(prefix="run-", dir=root / "work") as directory:
            checkout = Path(directory) / "checkout"
            git(["clone", "--no-checkout", "--depth", "1", "--single-branch", "--branch",
                 branch, ORIGIN, str(checkout)], root, env, 120)
            if git(["rev-parse", "HEAD"], checkout, env) != sha:
                raise WatcherError("wrong_checkout_sha")
            git(["checkout", "--detach", sha], checkout, env)
            if git(["status", "--porcelain=v1", "--untracked-files=all"], checkout, env):
                raise WatcherError("dirty_checkout")
            stage = "validation"
            args = [sys.executable, "-I", str(checkout / "scripts" / "validate_windows.py"),
                    "--repo", str(checkout), "--sha", sha, "--uv", str(uv)]
            if offline:
                args.append("--offline")
            observed, text = job_command(args, checkout, env, 600)
            report["validation"]["exit_code"] = observed
            try:
                child = json.loads(text)
            except ValueError:
                raise WatcherError("invalid_validation_json") from None
            if not accept_report(child, sha, observed):
                raise WatcherError("validation_not_accepted")
            # Only retain the approved summary, not raw stdout/stderr.
            report["validation"]["report"] = child
            stage = "final_checkout"
            if git(["rev-parse", "HEAD"], checkout, env) != sha or git(
                    ["status", "--porcelain=v1", "--untracked-files=all"], checkout, env):
                raise WatcherError("checkout_changed")
            stage = "cleanup"
        stage = "final_authorization"
        check_remote(branch, sha, root, env)
        if read_request(request_path) != request:
            raise WatcherError("approval_changed")
        report["status"] = "passed"
        exit_code = 0
    except WatcherError as error:
        report["error"] = {"stage": stage, "code": error.code}
        exit_code = error.exit_code
    except KeyboardInterrupt:
        report["error"] = {"stage": stage, "code": "interrupted"}
        exit_code = 130
    except Exception as error:
        report["error"] = {"stage": stage, "code": "watcher_error",
                           "type": type(error).__name__}
    if exit_code != 0:
        report["status"] = "failed"
        # A child exit 0 is not a successful outer acceptance.
        report["validation"]["child_exit_code"] = report["validation"]["exit_code"]
        report["validation"]["exit_code"] = exit_code
    report["finished_at"] = now()
    report["duration_ms"] = round((time.monotonic() - started) * 1000)
    atomic_json(report_path, report)
    print(json.dumps({"sha": sha, "status": report["status"],
                      "validation": {"exit_code": exit_code}}, ensure_ascii=True))
    return exit_code



# Standing authorization is enabled only in the independently installed watcher.
REPO = "hamdkose-ctrl/Jarvis-V3"
REPO_ID = 1490690572
OWNER = "hamdkose-ctrl"
WORKFLOW_ID = 447913502


def github_environment():
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("GH_", "GITHUB_", "GIT_", "PYTHON", "UV_"))
           and key.upper() != "VIRTUAL_ENV"}
    env.update(GH_HOST="github.com", GH_PROMPT_DISABLED="1", GH_PAGER="cat",
               GH_NO_UPDATE_NOTIFIER="1", GH_NO_EXTENSION_UPDATE_NOTIFIER="1")
    return env


def github_api(gh, root, endpoint, *arguments):
    code, output = job_command([str(gh), "api", "--hostname", "github.com",
                                endpoint, *arguments], root, github_environment(), 60)
    if code != 0:
        raise WatcherError("github_api_failed")
    try:
        return json.loads(output)
    except (ValueError, UnicodeError):
        raise WatcherError("github_response_invalid") from None


def auto_config(path):
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if type(value) is not dict or set(value) != {"gh"} or type(value["gh"]) is not str:
        raise WatcherError("invalid_auto_config")
    gh = Path(value["gh"])
    if not gh.is_absolute() or gh.name.lower() != "gh.exe" or not gh.is_file():
        raise WatcherError("github_cli_unavailable")
    return gh


def repository_matches(value):
    return (isinstance(value, dict) and value.get("id") == REPO_ID
            and value.get("full_name") == REPO)


def select_pull(pulls):
    """One open owner-authored same-repo build branch, never a fork."""
    if not isinstance(pulls, list):
        raise WatcherError("github_response_invalid")
    candidates = []
    for pr in pulls:
        if not isinstance(pr, dict):
            continue
        head, base, user = pr.get("head"), pr.get("base"), pr.get("user")
        if not all(isinstance(v, dict) for v in (head, base, user)):
            continue
        ref, sha, number = head.get("ref"), head.get("sha"), pr.get("number")
        if (pr.get("state") != "open" or user.get("login") != OWNER
                or not repository_matches(head.get("repo"))
                or not repository_matches(base.get("repo")) or base.get("ref") != "main"
                or type(number) is not int or number <= 0
                or type(ref) is not str or not ref.startswith("build/")
                or not re.fullmatch(r"build/[A-Za-z0-9][A-Za-z0-9._/-]{0,193}", ref)
                or ".." in ref or "//" in ref or ref.endswith(("/", ".", ".lock"))
                or type(sha) is not str or not re.fullmatch(r"[0-9a-f]{40}", sha)):
            continue
        candidates.append((number, ref, sha))
    if len(candidates) > 1:
        raise WatcherError("multiple_approved_pulls")
    return candidates[0] if candidates else None


def successful_ci(runs, branch, sha):
    """Never take an older success when the newest exact run is failed or pending."""
    if not isinstance(runs, list):
        raise WatcherError("github_response_invalid")
    matching = [run for run in runs if isinstance(run, dict)
                and run.get("workflow_id") == WORKFLOW_ID
                and run.get("event") == "pull_request"
                and run.get("head_sha") == sha and run.get("head_branch") == branch
                and repository_matches(run.get("repository"))
                and repository_matches(run.get("head_repository"))
                and type(run.get("id")) is int and run["id"] > 0
                and type(run.get("run_attempt")) is int and run["run_attempt"] > 0]
    if not matching:
        return None
    latest = max(matching, key=lambda run: (run["id"], run["run_attempt"]))
    if latest.get("status") != "completed" or latest.get("conclusion") != "success":
        return None
    return latest["id"], latest["run_attempt"]


def matching_artifact(artifacts, run_id, sha):
    return isinstance(artifacts, list) and any(
        isinstance(item, dict) and item.get("name") == "windows-validation-" + sha
        and item.get("expired") is False
        and isinstance(item.get("workflow_run"), dict)
        and item["workflow_run"].get("id") == run_id
        and item["workflow_run"].get("head_sha") == sha for item in artifacts)


def github_pages(gh, root, endpoint):
    pages = github_api(gh, root, endpoint, "--paginate", "--slurp")
    if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
        raise WatcherError("github_response_invalid")
    return [item for page in pages for item in page]


def discover(gh, root):
    user = github_api(gh, root, "user")
    repo = github_api(gh, root, "repos/" + REPO)
    if (not isinstance(user, dict) or user.get("login") != OWNER
            or not repository_matches(repo) or repo.get("private") is not True):
        raise WatcherError("github_identity_mismatch")
    prefix = "repos/" + REPO
    candidate = select_pull(github_pages(
        gh, root, prefix + "/pulls?state=open&base=main&per_page=100"))
    if candidate is None:
        return None
    number, branch, sha = candidate
    # The API filters by exact SHA, not an old branch success.
    runs = github_api(gh, root, prefix + "/actions/workflows/" + str(WORKFLOW_ID)
                      + "/runs?event=pull_request&head_sha=" + sha + "&per_page=100")
    if not isinstance(runs, dict):
        raise WatcherError("github_response_invalid")
    ci = successful_ci(runs.get("workflow_runs"), branch, sha)
    if ci is None:
        return None
    run_id, attempt = ci
    artifacts = github_api(gh, root, prefix + "/actions/runs/" + str(run_id)
                           + "/artifacts?per_page=100")
    if not isinstance(artifacts, dict) or not matching_artifact(
            artifacts.get("artifacts"), run_id, sha):
        return None
    return number, branch, sha, run_id, attempt


def automatic_request(candidate):
    number, branch, sha, _, _ = candidate
    # Stable across timer ticks, restarts, publication retries and CI reruns.
    request_id = uuid.uuid5(uuid.NAMESPACE_URL,
                            f"jarvis-pc-v2:{REPO_ID}:{number}:{sha}").hex
    return {"branch": branch, "sha": sha, "request_id": request_id}


def clean_text(value, pattern):
    if type(value) is not str or not re.fullmatch(pattern, value):
        raise WatcherError("invalid_publish_summary")
    return value


def publication(report, request, candidate):
    """Only publish explicitly allowed diagnostics, never child stdout or secrets."""
    exit_code = completed_request_exit(report, request)
    if exit_code is None:
        raise WatcherError("terminal_report_invalid")
    number, branch, sha, run_id, ci_attempt = candidate
    attempt = clean_text(report.get("attempt_id"), r"[0-9a-f]{32}")
    duration = report.get("duration_ms")
    if type(duration) is not int or duration < 0:
        raise WatcherError("invalid_publish_summary")
    summary = {"schema_version": 1, "source": "physical_pc_watcher",
               **request, "attempt_id": attempt, "ci_run_id": run_id,
               "ci_run_attempt": ci_attempt, "status": report["status"],
               "duration_ms": duration,
               "started_at": clean_text(report.get("started_at"), r"[0-9T:+.Z-]{20,40}"),
               "finished_at": clean_text(report.get("finished_at"), r"[0-9T:+.Z-]{20,40}"),
               "validation": {"exit_code": exit_code}}
    if exit_code == 0:
        child = report["validation"]["report"]
        runtime, tests = child["runtime"], child["tests"]
        # Do not forward arbitrary nested data from the checkout.
        clean_runtime = {"platform": "win32", "implementation": "cpython",
                         "version": runtime["version"], "bits": 64, "free_threaded": False,
                         "sqlite": clean_text(runtime["sqlite"], r"[0-9.]{1,32}")}
        if "architecture" in runtime:
            clean_runtime["architecture"] = clean_text(runtime["architecture"], r"[A-Za-z0-9_-]{1,32}")
        skipped = [clean_text(item, r"[A-Za-z0-9_.]{1,200}") for item in tests["skipped"]]
        summary["validation"]["report"] = {
            "schema_version": 1, "sha": sha,
            "validation": {"exit_code": 0, "test_exit_code": 0},
            "runtime": clean_runtime, "uv_version": clean_text(child["uv_version"], r"[0-9.]{1,32}"),
            "stages": [{"name": name, "status": "ok"} for name in STAGES],
            "tests": {"ran": tests["ran"], "discovered_count": len(tests["discovered"]),
                      "skipped": skipped, "failures": 0, "errors": 0,
                      "expected_failures": 0, "unexpected_successes": 0,
                      "successful": True, "policy_error": None},
            "duration_ms": child["duration_ms"],
        }
    else:
        error = report.get("error")
        if isinstance(error, dict):
            summary["error"] = {
                "stage": clean_text(error.get("stage"), r"[a-z_]{1,40}"),
                "code": clean_text(error.get("code"), r"[a-z_]{1,60}")}
    marker = f"<!-- jarvis-pc-watcher:v2:{sha}:{request['request_id']}:{attempt} -->"
    body = (marker + "\n### Physical PC acceptance — " + report["status"].upper()
            + "\nExact SHA: `" + sha + "` · CI: "
            + f"https://github.com/{REPO}/actions/runs/{run_id}"
            + "\n\n```json\n" + json.dumps(summary, ensure_ascii=True, separators=(",", ":"))
            + "\n```")
    if len(body) > 16000:
        raise WatcherError("publish_summary_too_large")
    return marker, body


def publish(gh, root, candidate, report, request):
    marker, body = publication(report, request, candidate)
    endpoint = f"repos/{REPO}/issues/{candidate[0]}/comments"
    comments = github_pages(gh, root, endpoint + "?per_page=100")
    if any(isinstance(item, dict) and isinstance(item.get("user"), dict)
           and item["user"].get("login") == OWNER
           and isinstance(item.get("body"), str) and item["body"].startswith(marker)
           for item in comments):
        return
    response = github_api(gh, root, endpoint, "--method", "POST", "--raw-field", "body=" + body)
    if (not isinstance(response, dict) or not isinstance(response.get("user"), dict)
            or response["user"].get("login") != OWNER or response.get("body") != body
            or type(response.get("id")) is not int):
        raise WatcherError("publish_not_confirmed")


def run_automatic(root, uv, offline, gh):
    candidate = discover(gh, root)
    if candidate is None:
        return 0
    request = automatic_request(candidate)
    request_path = root / "request.json"
    if not request_path.exists() or read_request(request_path) != request:
        atomic_json(request_path, request)
    exit_code = run(root, uv, offline)
    report_path = root / "reports" / (request["sha"] + ".json")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if completed_request_exit(report, request) != exit_code:
        raise WatcherError("terminal_report_invalid")
    # A moved HEAD, closed PR or changed CI cannot publish a current acceptance.
    if discover(gh, root) != candidate:
        raise WatcherError("approval_changed")
    publish(gh, root, candidate, report, request)
    return exit_code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uv", required=True, type=Path)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    if sys.platform != "win32" or not args.uv.is_absolute() or not args.uv.is_file():
        print("Watcher requires Windows and an absolute installed uv executable.", file=sys.stderr)
        return 1
    root = Path(__file__).resolve().parent
    if any((p / ".git").exists() for p in (root, *root.parents)):
        print("Install the watcher outside the Git checkout.", file=sys.stderr)
        return 1
    try:
        with exclusive(root):
            (root / "work").mkdir(exist_ok=True)
            if (root / "auto.json").exists():
                return run_automatic(root, args.uv, args.offline, auto_config(root / "auto.json"))
            if not (root / "request.json").exists():
                return 0
            return run(root, args.uv, args.offline)
    except (WatcherError, OSError, ValueError) as error:
        print("Watcher stopped: " + (error.code if isinstance(error, WatcherError)
                                     else type(error).__name__), file=sys.stderr)
        return error.exit_code if isinstance(error, WatcherError) else 1


if __name__ == "__main__":
    raise SystemExit(main())
