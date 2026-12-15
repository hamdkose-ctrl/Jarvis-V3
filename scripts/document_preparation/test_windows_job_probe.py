"""Explicit Windows candidate process tests; no parser security claim."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from windows_job_probe import _limits, run_job, JobFailure


class JobProbeTests(unittest.TestCase):
    def test_limits_have_no_breakaway_and_one_process(self):
        value = _limits(512 * 1024 * 1024, 1000)
        self.assertEqual(value.BasicLimitInformation.LimitFlags, 0x2308)
        self.assertEqual(value.BasicLimitInformation.ActiveProcessLimit, 1)
        self.assertEqual(value.ProcessMemoryLimit, value.JobMemoryLimit)
        for memory, timeout in ((0, 1), (1, 0), (True, 1), (1, 0xffffffff)):
            with self.assertRaises(ValueError):
                _limits(memory, timeout)

    @unittest.skipUnless(sys.platform == "win32", "real Windows Job Object")
    def test_real_process_exit_timeout_and_no_child(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            exe = Path(sys.executable).resolve()
            def run(code, timeout=10000):
                return run_job(exe, ("-I", "-c", code), cwd=root,
                               memory_bytes=512 * 1024 * 1024, timeout_ms=timeout)
            self.assertEqual(run("from pathlib import Path; Path('done').write_text('ok')"), 0)
            self.assertEqual((root / "done").read_text(), "ok")
            with self.assertRaisesRegex(JobFailure, "job_timeout"):
                run("import time; time.sleep(30)", 100)
            # The child cannot be launched, or is terminated before executing.
            code = ("import subprocess,sys; "
                    "subprocess.run([sys.executable,'-I','-c',"
                    "\"from pathlib import Path; Path('escaped').write_text('bad')\"],check=True)")
            self.assertNotEqual(run(code), 0)
            self.assertFalse((root / "escaped").exists())
