from unittest import TestCase
from unittest.mock import patch

from jarvis.document_runtime.isolated_workspace import _temporary_reader_profile


class TemporaryReaderProfileTests(TestCase):
    def test_scope_removes_only_its_own_profile_when_reader_fails(self):
        events = []
        def create(name):
            events.append(("create", name))
            return "test-principal"
        def delete(name):
            events.append(("delete", name))
        with patch("jarvis.document_runtime.isolated_workspace._create_reader_profile", create), patch("jarvis.document_runtime.isolated_workspace._delete_reader_profile", delete):
            with self.assertRaisesRegex(RuntimeError, "reader failed"):
                with _temporary_reader_profile() as (name, principal):
                    self.assertEqual(principal, "test-principal")
                    raise RuntimeError("reader failed")
        self.assertEqual(events, [("create", name), ("delete", name)])

    def test_failed_creation_never_deletes_unowned_profile(self):
        with (patch("jarvis.document_runtime.isolated_workspace._create_reader_profile", side_effect=ValueError("profile not owned")),
              patch("jarvis.document_runtime.isolated_workspace._delete_reader_profile") as delete):
            with self.assertRaisesRegex(ValueError, "not owned"):
                with _temporary_reader_profile():
                    self.fail("setup must not yield")
            delete.assert_not_called()


class ReaderDirectoryCleanupTests(TestCase):
    def test_temporary_windows_lock_retries_only_cleanup(self):
        from unittest.mock import Mock
        from jarvis.document_runtime.isolated_workspace import _cleanup_reader_directory

        error = PermissionError("file is still busy")
        error.winerror = 32
        folder = Mock()
        folder.cleanup.side_effect = [error, error, None]
        with patch("jarvis.document_runtime.isolated_workspace.sleep") as wait:
            _cleanup_reader_directory(folder)
        self.assertEqual(folder.cleanup.call_count, 3)
        self.assertEqual([x.args[0] for x in wait.call_args_list], [0.1, 0.2])

    def test_permanent_or_unrelated_error_cannot_be_reported_as_clean(self):
        from unittest.mock import Mock
        from jarvis.document_runtime.isolated_workspace import _cleanup_reader_directory

        for winerror, retries in ((5, 5), (87, 0)):
            with self.subTest(winerror=winerror):
                error = PermissionError("could not clean scope")
                error.winerror = winerror
                folder = Mock()
                folder.cleanup.side_effect = error
                with patch("jarvis.document_runtime.isolated_workspace.sleep") as wait, self.assertRaises(PermissionError):
                    _cleanup_reader_directory(folder)
                self.assertEqual(folder.cleanup.call_count, retries + 1)
                self.assertEqual(wait.call_count, retries)
