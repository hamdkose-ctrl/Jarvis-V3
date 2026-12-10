import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis.paths import ProfilePaths, development_profile


class ProfilePathsTests(unittest.TestCase):
    def test_development_and_test_roots_are_separate_without_side_effects(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            with patch.dict(os.environ, {"LOCALAPPDATA": str(base / "local")}, clear=False):
                dev = development_profile()
            test = ProfilePaths(base / "test" / "profile")
            self.assertEqual(dev.root, base / "local" / "Jarvis-V3" / "development" / "profiles" / "default")
            self.assertEqual(dev.config_file, dev.root / "config.toml")
            self.assertEqual(dev.data_dir, dev.root / "data")
            self.assertEqual(dev.log_dir, dev.root / "logs")
            self.assertNotEqual(dev.root, test.root)
            self.assertEqual(list(base.iterdir()), [])

    def test_missing_local_app_data_fails_explicitly(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": ""}, clear=False):
            with self.assertRaises(RuntimeError):
                development_profile()

    def test_relative_profile_root_is_rejected(self):
        with self.assertRaises(ValueError):
            ProfilePaths(Path("relative"))
        with patch.dict(os.environ, {"LOCALAPPDATA": "relative"}, clear=False):
            with self.assertRaises(ValueError):
                development_profile()
