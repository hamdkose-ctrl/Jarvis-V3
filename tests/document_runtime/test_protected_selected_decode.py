from unittest import TestCase
from unittest.mock import Mock, patch

from jarvis.file_documents import DocumentIsolationUnavailable, SourceValue
from jarvis.file_identity import FileObservationError
from jarvis.document_runtime.protected_document_reader import protected_selected_decode


class ProtectedSelectedDecodeTests(TestCase):
    def test_exact_selected_read_uses_the_bounded_worker_and_checks_receipt(self):
        launch = Mock(return_value=([{"location": "Energy!A2", "text": "0012", "kind": "text"}], []))
        with patch("jarvis.document_runtime.wasm_preview_session._preview_rows", launch):
            decode = protected_selected_decode("pinned node", "pinned assets", profile="Jarvis.Once",
                                               staging="private staging")
            self.assertEqual(decode(".xlsx", b"x", {"sheet": "Energy", "range": (2, 1, 2, 1)}, "Energy!A2"),
                             (SourceValue("Energy!A2", "0012"),))
            launch.assert_called_once_with("pinned node", "pinned assets", "xlsx", b"x",
                                           ("Energy", "2", "1", "2", "1"),
                                           appcontainer_profile="Jarvis.Once", approved_root="private staging")
            launch.return_value = ([{"location": "Energy!B2", "text": "wrong", "kind": "text"}], [])
            with self.assertRaisesRegex(FileObservationError, "preview_source_mismatch"):
                decode(".xlsx", b"x", {"sheet": "Energy", "range": (2, 1, 2, 1)}, "Energy!A2")

    def test_does_not_launch_without_isolation_or_on_wrong_target(self):
        with patch("jarvis.document_runtime.wasm_preview_session._preview_rows") as launch:
            with self.assertRaises(DocumentIsolationUnavailable):
                protected_selected_decode("node", "assets", profile=None, staging="staging")
            decode = protected_selected_decode("node", "assets", profile="Jarvis.Once", staging="staging")
            with self.assertRaises(FileObservationError):
                decode(".pdf", b"fake", {"page": 3}, "page:4")
            with self.assertRaises(FileObservationError):
                decode(".pdf", b"fake", {"pdf_table": [1, 2]}, None)
            launch.assert_not_called()

    def test_word_requires_the_reviewed_body_only_receipt(self):
        row = {"location": "body:block:2:row:1:column:1", "text": "137 mm", "kind": "text"}
        launch = Mock(return_value=([row], ["docx_body_paragraphs_and_tables_only"]))
        with patch("jarvis.document_runtime.wasm_preview_session._preview_rows", launch):
            decode = protected_selected_decode("node", "assets", profile="Jarvis.Once", staging="staging")
            self.assertEqual(decode(".docx", b"x", {}, None), (SourceValue(**row),))
            launch.return_value = ([row], ["unknown_limit"])
            with self.assertRaisesRegex(FileObservationError, "preview_source_mismatch"):
                decode(".docx", b"x", {}, None)
