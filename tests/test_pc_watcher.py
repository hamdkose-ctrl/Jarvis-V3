"""Check the independent watcher envelope and real Windows process containment."""

import json
import os
import runpy
import sys
import tempfile
import time
import unittest
from pathlib import Path

watcher = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts" / "pc_watcher.py"))


class WatcherPolicyTests(unittest.TestCase):
    def test_wrong_sha_exit_or_incomplete_report_cannot_pass(self):
        sha = "a" * 40
        report = {"schema_version": 1, "sha": sha,
                  "validation": {"exit_code": 0, "test_exit_code": 0},
                  "tests": {"successful": True, "policy_error": None, "ran": 1},
                  "stages": [{"name": name, "status": "ok"} for name in watcher["STAGES"]]}
        accept = watcher["accept_report"]
        self.assertTrue(accept(report, sha, 0))
        self.assertFalse(accept(report, "b" * 40, 0))
        self.assertFalse(accept(report, sha, 1))
        report["stages"].pop()
        self.assertFalse(accept(report, sha, 0))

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
            marker = root / "survived"
            child = "import time,pathlib;time.sleep(4);pathlib.Path(" + repr(str(marker)) + ").touch()"
            parent = ("import subprocess,sys,time;subprocess.Popen([sys.executable,'-c',"
                      + repr(child) + "]);time.sleep(30)")
            with self.assertRaises(watcher["WatcherError"]) as result:
                watcher["job_command"]([sys.executable, "-I", "-c", parent],
                                       root, dict(os.environ), 2)
            self.assertEqual(result.exception.code, "process_tree_timeout")
            time.sleep(4.5)
            self.assertFalse(marker.exists())
