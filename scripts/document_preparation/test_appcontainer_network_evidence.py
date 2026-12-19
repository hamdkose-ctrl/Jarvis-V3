import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from probe_appcontainer import explicit_policy_denial, run_probe


class AppContainerNetworkEvidenceTests(unittest.TestCase):
    def test_only_an_observed_denial_with_reachable_baseline_counts(self):
        self.assertTrue(explicit_policy_denial("os_error", 10013, True))
        self.assertFalse(explicit_policy_denial("os_error", 10013, False))
        for state, code in (("timeout", None), ("connected", None), ("os_error", 10061),
                            ("os_error", 10051), ("os_error", None), ("os_error", True)):
            with self.subTest(state=state, code=code):
                self.assertFalse(explicit_policy_denial(state, code, True))

    @unittest.skipUnless(sys.platform == "win32", "Windows AppContainer probe entry")
    def test_correlated_record_without_filter_origin_does_not_upgrade_timeout(self):
        def child(_executable, _argv, *, cwd, **_):
            result = dict(approved_read=True, private_read_denied=True, private_write_denied=True,
                          secret_environment_absent=True, probe_pid=100,
                          loopback={"outcome": "timeout", "winerror": None})
            Path(cwd, "result.json").write_text(json.dumps(result), encoding="utf-8")
            return 0

        with TemporaryDirectory() as directory:
            allowed = Path(directory).resolve() / "allowed"
            denied = Path(directory).resolve() / "denied"
            allowed.mkdir()
            denied.mkdir()
            with (patch("probe_appcontainer.run_job", side_effect=child),
                  patch("probe_appcontainer.native_image_path", return_value=r"\Device\Volume\fixture.exe"),
                  patch("probe_appcontainer.read_matching_security_records",
                        return_value=("matched_block", (42,)))):
                result = run_probe("fixture", sys.executable, allowed, denied, memory_bytes=10**8,
                                   timeout_ms=4000, audit_security_log=True)
        self.assertTrue(result["loopback"]["baseline_reached"])
        self.assertEqual(result["loopback"]["matching_block_records"], (42,))
        self.assertFalse(result["loopback_denied"])
