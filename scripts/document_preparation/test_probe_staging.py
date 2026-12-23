"""Portable staging checks, not a Windows ACL acceptance."""
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest

from jarvis.document_runtime.isolated_workspace import approved_directory, fixture_directory, staging_directory


class ProbeStagingTests(unittest.TestCase):
    def test_default_staging_is_unique_and_cleaned(self):
        with staging_directory() as first, staging_directory() as second:
            self.assertNotEqual(first, second)
            (first / "input.bin").write_bytes(b"synthetic")
            self.assertTrue(first.is_absolute())
        self.assertFalse(first.exists())
        self.assertFalse(second.exists())

    def test_provisioned_fixture_preserves_parent_and_cleans_child(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            keep = root / "keep.txt"
            keep.write_bytes(b"keep")
            with fixture_directory(root) as child:
                self.assertEqual(child.parent, root)
                (child / "data").write_bytes(b"fixture")
            self.assertFalse(child.exists())
            self.assertEqual(keep.read_bytes(), b"keep")

    def test_incomplete_isolation_configuration_rejected(self):
        for profile, root in (("Jarvis.Probe", None), (None, Path.cwd())):
            with self.subTest(profile=profile, root=root):
                with self.assertRaisesRegex(ValueError, "required_together"):
                    with staging_directory(profile, root):
                        self.fail("unexpected staging")

    @unittest.skipIf(sys.platform == "win32", "non-Windows rejection")
    def test_non_windows_isolation_does_not_fall_back(self):
        with self.assertRaisesRegex(ValueError, "requires_windows"):
            with staging_directory("Jarvis.Probe", Path.cwd()):
                self.fail("unexpected unrestricted staging")

    def test_relative_or_non_directory_root_rejected(self):
        with self.assertRaisesRegex(ValueError, "absolute_approved_root_required"):
            approved_directory(Path("relative"))
        with TemporaryDirectory() as temp:
            file = Path(temp).resolve() / "not-a-directory"
            file.write_bytes(b"file")
            with self.assertRaisesRegex(ValueError, "unsafe_approved_root"):
                approved_directory(file)



class StagedInputBoundaryTests(unittest.TestCase):
    def test_only_the_fixture_working_directory_and_exact_input_leaf_can_be_read(self):
        import os
        from jarvis.document_runtime.isolated_workspace import read_staged_input

        with TemporaryDirectory() as parent:
            root = Path(parent).resolve()
            stage = root / "stage"
            stage.mkdir()
            (stage / "input.bin").write_bytes(b"pattern")
            (root / "input.bin").write_bytes(b"outside")
            previous = Path.cwd()
            try:
                os.chdir(stage)
                self.assertEqual(read_staged_input(stage, "input.bin", expected_bytes=7), b"pattern")
                with self.assertRaises(ValueError):
                    read_staged_input(root, "input.bin", expected_bytes=7)
                with self.assertRaises(ValueError):
                    read_staged_input(stage, "../input.bin", expected_bytes=7)
                with self.assertRaises(ValueError):
                    read_staged_input(stage, "input.bin", expected_bytes=6)
                with self.assertRaises(ValueError):
                    read_staged_input(stage, "input.bin", expected_bytes=8)
            finally:
                os.chdir(previous)
