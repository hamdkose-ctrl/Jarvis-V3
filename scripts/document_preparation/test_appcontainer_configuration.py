"""Portable checks for the explicit AppContainer launch configuration."""
import unittest
from jarvis.document_runtime.windows_job_probe import _profile_name, _minimal_environment, JobFailure


class AppContainerConfigurationTests(unittest.TestCase):
    def test_profile_validation(self):
        self.assertEqual(_profile_name("Jarvis.Document.Probe"), "Jarvis.Document.Probe")
        for value in ("", "a/b", "a b", "Türkçe", None, "a" * 65):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    _profile_name(value)

    def test_environment_is_explicit_and_terminated(self):
        block = _minimal_environment(r"C:\fixture", r"C:\Windows")
        entries = "".join(block).split("\0")
        self.assertEqual(entries[:7], [r"APPDATA=C:\fixture", r"LOCALAPPDATA=C:\fixture",
                                      r"SystemRoot=C:\Windows", r"TEMP=C:\fixture",
                                      r"TMP=C:\fixture", r"USERPROFILE=C:\fixture",
                                      r"WINDIR=C:\Windows"])
        self.assertEqual(set(entries[7:]), {""})
        with self.assertRaises(JobFailure):
            _minimal_environment(r"C:\fixture", None)
