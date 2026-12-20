"""One explicit desktop conversion through the real Core and Windows Worker."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
import sys
import time
import unittest

from jarvis.__main__ import text_session
from jarvis.desktop_session import DesktopSession
from jarvis.memory import Memory
from jarvis.paths import ProfilePaths


@unittest.skipUnless(sys.platform == "win32", "native Windows file effect")
class DesktopExportTests(unittest.TestCase):
    def test_explicit_csv_export_uses_bound_source_and_verified_output(self):
        try:
            from openpyxl import load_workbook
        except ImportError:
            self.skipTest("developer workbook codec is optional")
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            src=root/"data.csv"
            raw=b'Key,Amount\n0012,=2+2\n'
            src.write_bytes(raw)
            target=root/"amounts.xlsx"
            session=DesktopSession(Mock())
            output_identities=[]
            def submitted(saved, *, ticket):
                output_identities.append(saved)
            session.verified_document_export=submitted
            profile=ProfilePaths(root/"profile")
            conversation=Memory(profile).create_conversation(datetime.now(timezone.utc))
            def configure(origin,*unused):
                session._text_origin=origin
                self.assertTrue(session._submit_document_export(str(src),str(target)))
                session._requests.put(None)
            session.configure=configure
            with redirect_stdout(StringIO()), patch("jarvis.__main__.brain_decide") as brain:
                self.assertEqual(text_session(profile,time.perf_counter(),hub=None,desktop=session,
                                              conversation_id=conversation),0)
            brain.assert_not_called()
            self.assertEqual(len(output_identities),1)
            self.assertEqual(output_identities[0].selection.path,target)
            self.assertEqual(src.read_bytes(),raw)
            book=load_workbook(target,data_only=False)
            try:
                self.assertEqual(book.active["A2"].value,"0012")
                self.assertEqual((book.active["B2"].value,book.active["B2"].data_type),("=2+2","s"))
            finally:
                book.close()

    def test_normal_csv_export_rejects_structured_reader_even_when_injected(self):
        from jarvis.file_documents import LocalStructuredPreview, SourceValue
        with TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "input.pdf"
            path.write_bytes(b"fixture PDF")
            reader = LocalStructuredPreview(lambda _kind, _data: (SourceValue("page:1", "fixture"),))
            with patch("jarvis.desktop_session.csv_workbook_available", return_value=True):
                session = DesktopSession(Mock(), structured_preview=reader)
            self.assertIsNone(session._observe_document_export(str(path)))
            self.assertFalse(session._submit_document_export(reader.select(path), str(path.with_suffix(".txt"))))

    def test_pdf_search_is_off_without_an_explicit_search_reader(self):
        from jarvis.file_documents import LocalStructuredPreview
        plain = DesktopSession(Mock())
        read_only = DesktopSession(Mock(), structured_preview=LocalStructuredPreview(Mock()))
        for session in (plain, read_only):
            self.assertFalse(session._submit_pdf_search("source.pdf", "7.3"))
            self.assertTrue(session._requests.empty())

    def test_missing_workbook_codec_keeps_normal_csv_export_off(self):
        with patch("jarvis.workbook_conversion._workbook_codec", side_effect=ImportError):
            session = DesktopSession(Mock())
        self.assertIsNone(session._observe_document_export("data.csv"))

    def test_ambiguous_csv_in_desktop_explains_how_to_continue(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source = root / "input.csv"
            raw = b"a,b;c\nd,e;f\n"
            source.write_bytes(raw)
            target = root / "output.xlsx"
            session = DesktopSession(Mock(), experimental_exports=True)
            profile = ProfilePaths(root / "profile")
            conversation = Memory(profile).create_conversation(datetime.now(timezone.utc))

            def configure(origin, *unused):
                session._text_origin = origin
                self.assertTrue(session._submit_document_export(str(source), str(target)))
                session._requests.put(None)

            session.configure = configure
            output = StringIO()
            with redirect_stdout(output), patch("jarvis.__main__.brain_decide") as brain:
                self.assertEqual(text_session(profile, time.perf_counter(), hub=None, desktop=session,
                                              conversation_id=conversation), 0)
            brain.assert_not_called()
            self.assertIn("CSV ayıracı belirsiz", output.getvalue())
            self.assertIn("Dosya oluşturulmadı", output.getvalue())
            self.assertNotIn(str(root), output.getvalue())
            self.assertFalse(target.exists())
            self.assertEqual(source.read_bytes(), raw)


    def test_word_pdf_defers_until_worker_and_reopens_exact_bytes(self):
        from jarvis.document_conversion import reopen_selected_export
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            src, target = root / "fixture.docx", root / "fixture.pdf"
            raw = b"PK\x03\x04synthetic selected document"
            src.write_bytes(raw)
            occupied = root / "occupied.pdf"
            occupied.write_bytes(b"keep")
            pdf = b"%PDF-1.7\nsynthetic adapter output\n%%EOF\n"
            engine = Mock(return_value=pdf)
            normal = DesktopSession(Mock(), office_pdf_converters={".docx":engine})
            self.assertIsNone(normal._observe_document_export(src, office_pdf=True))
            test = DesktopSession(Mock(), experimental_exports=True, office_pdf_converters={".docx":engine})
            self.assertIsNone(test._observe_document_export(src))
            choice, suffix = test._observe_document_export(src, office_pdf=True)
            self.assertEqual(suffix, ".pdf")
            self.assertFalse(test._submit_document_export(choice, root / "wrong.txt"))
            self.assertFalse(test._submit_document_export(choice, occupied))
            engine.assert_not_called()
            saved = []
            test.verified_document_export = lambda result, **_: saved.append(result)
            profile = ProfilePaths(root / "profile")
            cid = Memory(profile).create_conversation(datetime.now(timezone.utc))

            def configure(origin, *unused):
                test._text_origin = origin
                self.assertTrue(test._submit_document_export(choice, target))
                engine.assert_not_called()
                test._requests.put(None)

            test.configure = configure
            with redirect_stdout(StringIO()), patch("jarvis.__main__.brain_decide") as brain:
                self.assertEqual(text_session(profile, time.perf_counter(), hub=None, desktop=test,
                                              conversation_id=cid), 0)
            brain.assert_not_called()
            engine.assert_called_once_with(raw)
            self.assertEqual(reopen_selected_export(saved[0]), pdf)
            self.assertEqual(src.read_bytes(), raw)
            self.assertEqual(occupied.read_bytes(), b"keep")

    def test_word_pdf_invalid_result_and_changed_source(self):
        from jarvis.document_conversion import prepare_selected_export, save_selected_export
        from jarvis.file_documents import FileObservationError
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            src = root / "fixture.docx"
            src.write_bytes(b"PK\x03\x04fixture")
            out = root / "out.pdf"
            engine = Mock(return_value=b"%PDF-1.7\ntruncated")
            test = DesktopSession(Mock(), experimental_exports=True, office_pdf_converters={".docx":engine})
            choice, _ = test._observe_document_export(src, office_pdf=True)
            with self.assertRaisesRegex(FileObservationError, "invalid_office_pdf_output"):
                prepare_selected_export(choice, out)
            engine.return_value = b"%PDF-1.7\nsynthetic receipt\n%%EOF\n"
            prepared = prepare_selected_export(choice, out)
            src.write_bytes(b"PK\x03\x04replacement")
            with self.assertRaises(FileObservationError):
                save_selected_export(prepared, admit=Mock(return_value=True))
            self.assertFalse(out.exists())

    def test_excel_pdf_uses_same_export_path_without_opening_word_engine(self):
        from jarvis.document_conversion import prepare_selected_export, save_selected_export, reopen_selected_export
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            src=root/"book.xlsx"
            raw=b"PK\x03\x04synthetic workbook"
            src.write_bytes(raw)
            word=Mock()
            excel=Mock(return_value=b"%PDF-1.7\nsynthetic spreadsheet receipt\n%%EOF\n")
            test=DesktopSession(Mock(), experimental_exports=True, office_pdf_converters={".docx":word, ".xlsx":excel})
            selection, suffix=test._observe_document_export(src, office_pdf=True)
            self.assertEqual(suffix,".pdf")
            self.assertIsNone(test._observe_document_export(src, office_pdf=True, sheet="Energy"))
            excel.assert_not_called()
            binding=prepare_selected_export(selection,root/"book.pdf")
            saved=save_selected_export(binding,admit=Mock(return_value=True))
            self.assertEqual(reopen_selected_export(saved),excel.return_value)
            self.assertEqual(src.read_bytes(),raw)
            excel.assert_called_once_with(raw)
            word.assert_not_called()

    def test_pdf_table_xlsx_requires_exact_page_index_and_source(self):
        from hashlib import sha256
        from jarvis.document_conversion import (PdfTableWorkbook, select_pdf_table_xlsx,
                                                prepare_selected_export, save_selected_export)
        from jarvis.file_documents import FileObservationError
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            src=root/"fixture.pdf"; src.write_bytes(b"%PDF-1.4\nfixture")
            dst=root/"table.xlsx"
            digest=sha256(src.read_bytes()).hexdigest()
            convert=Mock(return_value=PdfTableWorkbook(1,1,digest,b"PK\x03\x04receipt"))
            binding=select_pdf_table_xlsx(src,1,2,convert=convert)
            convert.assert_not_called()
            with self.assertRaisesRegex(FileObservationError,"invalid_pdf_table_output"):
                prepare_selected_export(binding,dst)
            convert.return_value=PdfTableWorkbook(1,2,"0"*64,b"PK\x03\x04receipt")
            with self.assertRaisesRegex(FileObservationError,"invalid_pdf_table_output"):
                prepare_selected_export(binding,dst)
            self.assertFalse(dst.exists())
            with self.assertRaises(FileObservationError):
                select_pdf_table_xlsx(src,1,0,convert=convert)
            convert.return_value=PdfTableWorkbook(1,2,digest,b"PK\x03\x04receipt")
            result=prepare_selected_export(binding,dst)
            src.write_bytes(b"%PDF-1.4\nreplaced")
            with self.assertRaises(FileObservationError):
                save_selected_export(result,admit=lambda _target: True)
            self.assertFalse(dst.exists())

    def test_pdf_docx_deferred_and_binds_reopened_result(self):
        from hashlib import sha256
        from jarvis.document_conversion import (PdfEditableDocx, prepare_selected_export,
                                                save_selected_export, reopen_selected_export)
        from jarvis.file_documents import FileObservationError
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            src=root/"fixture.pdf"
            raw=b"%PDF-1.4\nfixture"
            src.write_bytes(raw)
            target=root/"output.docx"
            taken=root/"taken.docx"; taken.write_bytes(b"keep")
            convert=Mock(return_value=PdfEditableDocx("0"*64, b"PK\x03\x04test artifact"))
            standard=DesktopSession(Mock(),pdf_docx_converter=convert)
            self.assertIsNone(standard._observe_document_export(src,pdf_docx=True))
            test=DesktopSession(Mock(),experimental_exports=True,pdf_docx_converter=convert)
            choice, suffix=test._observe_document_export(src,pdf_docx=True)
            self.assertEqual(suffix,".docx")
            self.assertFalse(test._submit_document_export(choice,taken))
            self.assertIsNone(test._observe_document_export(src,pdf_docx=True,pdf_table=(1,1)))
            convert.assert_not_called()
            with self.assertRaisesRegex(FileObservationError,"invalid_pdf_docx_output"):
                prepare_selected_export(choice,target)
            data=b"PK\x03\x04test artifact"
            convert.return_value=PdfEditableDocx(sha256(raw).hexdigest(),data)
            candidate=prepare_selected_export(choice,target)
            result=save_selected_export(candidate,admit=lambda _target: True)
            self.assertEqual(reopen_selected_export(result),data)
            self.assertEqual(src.read_bytes(),raw)
            self.assertEqual(taken.read_bytes(),b"keep")
