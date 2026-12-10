"""Check the independent watcher envelope and real Windows process containment."""

import copy
import os
import runpy
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

watcher = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "pc_watcher.py"))


class WatcherPolicyTests(unittest.TestCase):
    @staticmethod
    def complete_report(sha):
        runtime = {"platform": "win32", "implementation": "cpython",
                   "version": [3, 14, 11], "bits": 64, "free_threaded": False,
                   "sqlite": "3.50.4"}
        return {"schema_version": 1, "sha": sha,
                "validation": {"exit_code": 0, "test_exit_code": 0},
                "runtime": runtime, "installed_runtime": dict(runtime),
                "uv_version": "0.13.13", "duration_ms": 100,
                "tests": {"successful": True, "policy_error": None, "ran": 2,
                          "discovered": ["example.actual", "example.other_platform"],
                          "skipped": ["example.other_platform"], "failures": 0,
                          "errors": 0, "expected_failures": 0, "unexpected_successes": 0},
                "stages": [{"name": name, "status": "ok"} for name in watcher["STAGES"]]}

    def test_wrong_sha_exit_or_incomplete_report_cannot_pass(self):
        sha = "a" * 40
        report = self.complete_report(sha)
        accept = watcher["accept_report"]
        self.assertTrue(accept(report, sha, 0))
        self.assertFalse(accept(report, "b" * 40, 0))
        self.assertFalse(accept(report, sha, 1))
        for key, value in (("ran", 0), ("ran", 1), ("errors", 1),
                           ("skipped", report["tests"]["discovered"]),
                           ("discovered", []), ("failures", False)):
            with self.subTest(key=key, value=value):
                damaged = copy.deepcopy(report)
                damaged["tests"][key] = value
                self.assertFalse(accept(damaged, sha, 0))
        for key in ("runtime", "installed_runtime", "duration_ms", "uv_version"):
            damaged = copy.deepcopy(report)
            del damaged[key]
            self.assertFalse(accept(damaged, sha, 0))
        report["stages"].pop()
        self.assertFalse(accept(report, sha, 0))

    def test_previous_terminal_record_requires_complete_matching_evidence(self):
        request = {"sha": "a" * 40, "branch": "build/test", "request_id": "b" * 32}
        previous = {"schema_version": 1, "source": "physical_pc_watcher",
                    **request, "status": "passed", "finished_at": "2026-12-10T00:00:00+00:00",
                    "validation": {"exit_code": 0, "report": self.complete_report(request["sha"])}}
        cached = watcher["completed_request_exit"]
        self.assertEqual(cached(previous, request), 0)
        for key, value in (("sha", "c" * 40), ("branch", "other"), ("request_id", "d" * 32)):
            self.assertIsNone(cached(previous, dict(request, **{key: value})))
        damaged = copy.deepcopy(previous)
        del damaged["validation"]["report"]
        self.assertIsNone(cached(damaged, request))
        damaged = copy.deepcopy(previous)
        damaged["validation"]["exit_code"] = 1
        self.assertIsNone(cached(damaged, request))
        self.assertIsNone(cached(dict(previous, status="running"), request))
        self.assertIsNone(cached(dict(previous, status="failed"), request))

    def test_request_is_strict_and_atomic(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "request.json"
            request = {"sha": "a" * 40, "branch": "build/test", "request_id": "b" * 32}
            watcher["atomic_json"](path, request)
            self.assertEqual(watcher["read_request"](path), request)
            request["branch"] = "../other"
            watcher["atomic_json"](path, request)
            with self.assertRaises(watcher["WatcherError"]):
                watcher["read_request"](path)
            self.assertEqual(list(Path(directory).iterdir()), [path])

    def test_windows_job_timeout_stops_descendant(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            started = root / "started"
            marker = root / "survived"
            child = ("import time,pathlib;pathlib.Path(" + repr(str(started)) + ").touch();"
                     "time.sleep(7);pathlib.Path(" + repr(str(marker)) + ").touch()")
            parent = ("import subprocess,sys,time;subprocess.Popen([sys.executable,'-c',"
                      + repr(child) + "]);time.sleep(30)")
            with self.assertRaises(watcher["WatcherError"]) as result:
                watcher["job_command"]([sys.executable, "-I", "-c", parent],
                                       root, dict(os.environ), 5)
            self.assertEqual(result.exception.code, "process_tree_timeout")
            self.assertTrue(started.exists(), "The descendant must really have started")
            time.sleep(7.5)
            self.assertFalse(marker.exists())


    def test_auto_discovery_only_approved_exact_success(self):
        repository = {"id": watcher["REPO_ID"], "full_name": watcher["REPO"]}
        sha = "a" * 40
        pr = {"number": 4, "state": "open", "user": {"login": watcher["OWNER"]},
              "head": {"ref": "build/02-provider", "sha": sha, "repo": repository},
              "base": {"ref": "main", "repo": repository}}
        select = watcher["select_pull"]
        self.assertEqual(select([pr]), (4, "build/02-provider", sha))
        for path, value in ((("head", "repo"), {"id": 123, "full_name": "fork/other"}),
                            (("head", "ref"), "main"), (("base", "ref"), "other"),
                            (("user", "login"), "unknown")):
            damaged = copy.deepcopy(pr)
            damaged[path[0]][path[1]] = value
            self.assertIsNone(select([damaged]))
        with self.assertRaises(watcher["WatcherError"]):
            select([pr, dict(pr, number=5)])
        run = {"id": 123, "run_attempt": 1, "workflow_id": watcher["WORKFLOW_ID"],
               "event": "pull_request", "head_sha": sha, "head_branch": "build/02-provider",
               "head_repository": repository, "repository": repository,
               "status": "completed", "conclusion": "success"}
        ci = watcher["successful_ci"]
        self.assertEqual(ci([run], "build/02-provider", sha), (123, 1))
        self.assertIsNone(ci([run], "build/02-provider", "b" * 40))
        self.assertIsNone(ci([run, dict(run, id=124, conclusion="failure")], "build/02-provider", sha))
        self.assertIsNone(ci([run, dict(run, run_attempt=2, status="in_progress")], "build/02-provider", sha))
        self.assertIsNone(ci([dict(run, workflow_id=1)], "build/02-provider", sha))
        artifact = {"name": "windows-validation-" + sha, "expired": False,
                    "workflow_run": {"id": 123, "head_sha": sha}}
        self.assertTrue(watcher["matching_artifact"]([artifact], 123, sha))
        self.assertFalse(watcher["matching_artifact"]([dict(artifact, expired=True)], 123, sha))
        self.assertFalse(watcher["matching_artifact"]([artifact], 124, sha))

    def test_auto_request_and_publish_retry_preserve_one_attempt(self):
        candidate = (4, "build/02-provider", "a" * 40, 123, 1)
        request = watcher["automatic_request"](candidate)
        self.assertEqual(request, watcher["automatic_request"]((*candidate[:3], 124, 2)))
        self.assertNotEqual(request, watcher["automatic_request"]((4, candidate[1], "b" * 40, 124, 1)))
        report = {"schema_version": 1, "source": "physical_pc_watcher",
                  **request, "attempt_id": "c" * 32, "status": "passed",
                  "started_at": "2026-12-10T00:00:00+00:00",
                  "finished_at": "2026-12-10T00:00:01+00:00", "duration_ms": 1000,
                  "validation": {"exit_code": 0, "report": self.complete_report(request["sha"])}}
        report["validation"]["report"]["private_payload"] = "must_not_publish"
        marker, body = watcher["publication"](report, request, candidate)
        self.assertIn(marker, body)
        self.assertNotIn("must_not_publish", body)
        with self.assertRaises(watcher["WatcherError"]):
            watcher["publication"](dict(report, status="running"), request, candidate)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "reports").mkdir()
            watcher["atomic_json"](root / "reports" / (request["sha"] + ".json"), report)
            # Exercise the actual runner's completed-request path, not a new fake PASS.
            namespace = watcher["run_automatic"].__globals__
            with patch.dict(namespace, {"discover": lambda gh, root: candidate,
                                       "check_remote": lambda *args: None}):
                with patch.dict(namespace, {"publish": lambda *args: (_ for _ in ()).throw(
                        watcher["WatcherError"]("github_api_failed"))}):
                    with self.assertRaises(watcher["WatcherError"]):
                        watcher["run_automatic"](root, root / "uv.exe", False, root / "gh.exe")
                sent = []
                with patch.dict(namespace, {"publish": lambda *args: sent.append(args)}):
                    self.assertEqual(watcher["run_automatic"](root, root / "uv.exe", False, root / "gh.exe"), 0)
                self.assertEqual(len(sent), 1)
                self.assertEqual(sent[0][3]["attempt_id"], report["attempt_id"])
            decisions = iter((candidate, None))
            with patch.dict(namespace, {"discover": lambda *args: next(decisions),
                                       "check_remote": lambda *args: None,
                                       "publish": lambda *args: self.fail("stale result published")}):
                with self.assertRaises(watcher["WatcherError"]):
                    watcher["run_automatic"](root, root / "uv.exe", False, root / "gh.exe")
