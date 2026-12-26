import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jarvis.pdf_sandbox import PdfSandboxError, _job_limits, _minimal_environment, run_pdf_job


class PdfSandboxTests(unittest.TestCase):
    def test_job_is_single_process_and_has_kill_on_close_and_memory_limit(self):
        policy = _job_limits(123456)
        self.assertEqual(policy.BasicLimitInformation.ActiveProcessLimit, 1)
        self.assertEqual(policy.BasicLimitInformation.LimitFlags, 0x2308)
        self.assertEqual((policy.ProcessMemoryLimit, policy.JobMemoryLimit), (123456, 123456))
        with self.assertRaises(ValueError):
            _job_limits(0)

    def test_guest_environment_contains_only_system_and_owned_folder(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-token"}):
            env = "".join(_minimal_environment(Path("C:/test"), "C:/Windows"))
        names = {line.split("=")[0].upper() for line in env.split("\0") if line}
        self.assertEqual(names, {"SYSTEMROOT", "WINDIR", "TEMP", "TMP",
                                 "USERPROFILE", "APPDATA", "LOCALAPPDATA"})
        self.assertNotIn("test-token", env)

    def test_missing_profile_or_worker_never_calls_windows_launch(self):
        with TemporaryDirectory() as root, patch("jarvis.pdf_sandbox._api") as api:
            with self.assertRaises((ValueError, PdfSandboxError)):
                run_pdf_job(Path(root) / "python.exe", (), cwd=Path(root),
                            memory_bytes=12345, timeout_seconds=1,
                            profile=None, stop=lambda: False)
        api.assert_not_called()
