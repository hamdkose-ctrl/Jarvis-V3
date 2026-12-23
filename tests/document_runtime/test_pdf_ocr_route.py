"""PDF OCR routing; an empty page does not mean decode failure."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from jarvis.file_documents import SourceValue
from jarvis.file_identity import FileObservationError
from jarvis.document_runtime.wasm_preview_session import synthetic_preview


class PdfOcrRouteTests(unittest.TestCase):
    def test_only_verified_empty_page_invokes_opt_in_ocr(self):
        with TemporaryDirectory() as temp:
            root=Path(temp).resolve()
            node=root/"node.exe"
            node.touch()
            ocr=Mock(return_value=(SourceValue("page:2:ocr:line:1", "Tarama"),))
            reader=synthetic_preview(node, root, pdf_page=2, xlsx_sheet="Sheet",
                                     xlsx_range=(1, 1, 1, 1), pdf_ocr=ocr)
            from hashlib import sha256
            data=b"fixture"
            doc_hash=sha256(data).hexdigest()

            def receipt(text, *, source=doc_hash, page=2, flags=()):
                def child(*args, cwd, **kwargs):
                    (cwd/"preview.json").write_text(json.dumps({
                        "schema":1, "source_sha256":source, "limitations":list(flags),
                        "values":[{"location":f"page:{page}","kind":"text","text":text}],
                    }), "utf-8")
                    return 0
                return child

            verified_empty=("pdf_selected_page_no_text",)
            with patch("jarvis.document_runtime.wasm_preview_session._verified_module",return_value=b"fixture"):
                for maker,reason in [(receipt("",flags=verified_empty,source="bad"),"preview_child_failed"),
                                     (receipt("",flags=verified_empty,page=3),"preview_source_mismatch")]:
                    with patch("jarvis.document_runtime.wasm_preview_session.run_job",side_effect=maker):
                        with self.assertRaisesRegex(FileObservationError,reason):
                            reader.decode(".pdf",data)
                with patch("jarvis.document_runtime.wasm_preview_session.run_job",return_value=1):
                    with self.assertRaisesRegex(FileObservationError,"preview_child_failed"):
                        reader.decode(".pdf",data)
                with patch("jarvis.document_runtime.wasm_preview_session.run_job",side_effect=receipt("Searchable")):
                    self.assertEqual(reader.decode(".pdf",data),(SourceValue("page:2","Searchable"),))
                ocr.assert_not_called()
                with patch("jarvis.document_runtime.wasm_preview_session.run_job",side_effect=receipt("",flags=verified_empty)):
                    self.assertEqual(reader.decode(".pdf",data),ocr.return_value)
                    ordinary=synthetic_preview(node,root,pdf_page=2,xlsx_sheet="Sheet",xlsx_range=(1,1,1,1))
                    with self.assertRaisesRegex(FileObservationError,"pdf_preview_text_unavailable"):
                        ordinary.decode(".pdf",data)
                ocr.assert_called_once_with(data,2)
