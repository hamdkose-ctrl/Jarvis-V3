from unittest import TestCase
from unittest.mock import patch

from probe_staging import _temporary_reader_profile


class TemporaryReaderProfileTests(TestCase):
    def test_scope_removes_only_its_own_profile_when_reader_fails(self):
        events = []
        def create(name):
            events.append(("create", name))
            return "test-principal"
        def delete(name):
            events.append(("delete", name))
        with patch("probe_staging._create_reader_profile", create), patch("probe_staging._delete_reader_profile", delete):
            with self.assertRaisesRegex(RuntimeError, "reader failed"):
                with _temporary_reader_profile() as (name, principal):
                    self.assertEqual(principal, "test-principal")
                    raise RuntimeError("reader failed")
        self.assertEqual(events, [("create", name), ("delete", name)])

    def test_failed_creation_never_deletes_unowned_profile(self):
        with (patch("probe_staging._create_reader_profile", side_effect=ValueError("profile not owned")),
              patch("probe_staging._delete_reader_profile") as delete):
            with self.assertRaisesRegex(ValueError, "not owned"):
                with _temporary_reader_profile():
                    self.fail("setup must not yield")
            delete.assert_not_called()
