import unittest

from probe_appcontainer import explicit_policy_denial


class AppContainerNetworkEvidenceTests(unittest.TestCase):
    def test_only_an_observed_denial_with_reachable_baseline_counts(self):
        self.assertTrue(explicit_policy_denial("os_error", 10013, True))
        self.assertFalse(explicit_policy_denial("os_error", 10013, False))
        for state, code in (("timeout", None), ("connected", None), ("os_error", 10061),
                            ("os_error", 10051), ("os_error", None), ("os_error", True)):
            with self.subTest(state=state, code=code):
                self.assertFalse(explicit_policy_denial(state, code, True))
