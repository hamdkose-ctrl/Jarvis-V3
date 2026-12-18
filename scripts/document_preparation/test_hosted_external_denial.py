import unittest
from hosted_isolation_diagnostic import external_denial


class ExternalDenialTests(unittest.TestCase):
    def test_unreachable_baseline_is_not_denial(self):
        self.assertFalse(external_denial(False, "os_error", 10013, [1]))

    def test_timeout_alone_is_not_denial(self):
        self.assertFalse(external_denial(True, "timeout", None, []))

    def test_connected_is_never_denial(self):
        self.assertFalse(external_denial(True, "connected", None, [1]))

    def test_explicit_denial_or_matching_event(self):
        self.assertTrue(external_denial(True, "os_error", 10013, []))
        self.assertTrue(external_denial(True, "timeout", None, [1]))
