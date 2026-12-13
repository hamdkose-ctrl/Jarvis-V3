"""Summarize a pinned Windows report without loading CI logs into the conversation."""
import argparse
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys
from tempfile import TemporaryDirectory

REPO = "hamdkose-ctrl/Jarvis-V3"


def gh(*args):
    return subprocess.run(["gh", *args, "--repo", REPO], check=True, capture_output=True,
                          encoding="utf-8", timeout=45).stdout


def current(number, sha):
    pr = json.loads(gh("pr", "view", number, "--json", "headRefOid,statusCheckRollup"))
    if pr["headRefOid"] != sha:
        sys.exit("PR head changed. Refresh the review.")
    checks = [c for c in pr["statusCheckRollup"] if c.get("workflowName") == "Windows acceptance"
              and c.get("name") == "Windows exact HEAD"]
    if len(checks) != 1 or checks[0].get("conclusion") != "SUCCESS":
        sys.exit("Windows check missing, ambiguous, pending or unsuccessful.")
    match = re.fullmatch(r"https://github\.com/" + REPO + r"/actions/runs/(\d+)/job/\d+",
                         checks[0]["detailsUrl"])
    if not match:
        sys.exit("Unexpected check URL.")
    return match[1]


def summarize(report, sha, policy):
    tests = report["tests"]
    stages = report["stages"]
    if (report["schema_version"] != 1 or report["sha"] != sha
            or any(type(report["validation"][k]) is not int or report["validation"][k] != 0
                   for k in ("exit_code", "test_exit_code"))
            or tests["policy_error"] is not None or policy["suite_policy"](tests) is not None
            or report["uv_version"] != policy["UV_VERSION"]
            or [s["name"] for s in stages] != ["runtime", "checkout", "uv_version", "lock_check",
                                               "locked_sync", "tests", "final_checkout", "cleanup"]
            or any(s["status"] != "ok" for s in stages)):
        sys.exit("Inconsistent or incomplete validation report.")
    for key in ("runtime", "installed_runtime"):
        policy["require_runtime"](report[key])
    return {**report["validation"], "ran": tests["ran"], "skipped": tests["skipped"],
            "runtime": report["installed_runtime"], "uv": report["uv_version"]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("number", type=int)
    parser.add_argument("sha")
    args = parser.parse_args()
    sha, number = args.sha, str(args.number)
    if args.number < 1 or not re.fullmatch("[a-f0-9]{40}", sha):
        parser.error("Provide a positive PR number and full SHA.")
    run = current(number, sha)
    info = json.loads(gh("run", "view", run, "--json", "headSha,event,conclusion,attempt"))
    if (info["headSha"], info["event"], info["conclusion"]) != (sha, "pull_request", "success"):
        sys.exit("Run does not match the PR.")
    with TemporaryDirectory() as folder:
        gh("run", "download", run, "-n", "windows-validation-" + sha, "-D", folder)
        report = json.loads((Path(folder) / "jarvis-windows-validation.json").read_bytes())
    policy = runpy.run_path(str(Path(__file__).resolve().parents[4] / "scripts/validate_windows.py"))
    try:
        summary = summarize(report, sha, policy)
    except policy["ValidationError"]:
        sys.exit("Unexpected Windows environment.")
    if current(number, sha) != run:
        sys.exit("Check changed while reading the report.")
    print(json.dumps(dict(sha=sha, run=run, attempt=info["attempt"], **summary)))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, LookupError, TypeError, subprocess.SubprocessError):
        sys.exit("Evidence unavailable. Check access, artifact expiry and report format.")
