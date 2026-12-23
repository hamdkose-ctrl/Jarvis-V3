import tempfile
import os
import sys
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
from time import perf_counter
from uuid import uuid4
from unittest.mock import Mock, patch

from jarvis.__main__ import text_session
from jarvis.core import Authorization, Instruction, Refusal, TrustedScope, authorize
from jarvis.decision import ActionProposal, Argument
from jarvis.request import ContextReference, RequestOrigin, RequestSource, UIInput
from jarvis.windows_worker import READ_SELECTED_TEXT, WindowsWorker
from jarvis.desktop_session import DesktopSession
from jarvis.recall.memory import Memory
from jarvis.paths import ProfilePaths


class SelectedFileSessionTests(unittest.TestCase):

    def test_whole_pdf_summary_and_passages_share_existing_lightweight_reader(self):
        from jarvis.file_documents import LocalStructuredPreview

        lines = Mock(return_value=("first section", "Keep a 15 cm overlap."))
        reader = LocalStructuredPreview(Mock(), pdf_folder_index=lines)
        desktop = DesktopSession(Mock(), structured_preview=reader)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "sample.pdf"
            path.write_bytes(b"GENERATED")
            with patch.object(desktop, "_submit_document_read", side_effect=lambda path, _, select: select(path)):
                summary = desktop._submit_document_summary(path, focus="overlap", whole_pdf=True)
                passage = desktop._submit_pdf_passages(path, ("15 cm overlap",))
            self.assertEqual([v.location for v in summary.selection.observe().values], ["page:1", "page:2"])
            self.assertIn("Sayfa 2: Keep a 15 cm overlap.", passage.read())
        self.assertEqual(lines.call_count, 2)
        reader.decode.assert_not_called()

    def test_pdf_revision_uses_existing_lightweight_reader_without_enabling_other_tools(self):
        from jarvis.file_documents import LocalStructuredPreview, PdfTextMatches, SourceValue

        lines = Mock(side_effect=lambda data: (data.decode(),))
        search = Mock(side_effect=lambda data, _: PdfTextMatches((SourceValue("page:1", data.decode()),), 1, 0, False))
        reader = LocalStructuredPreview(Mock(), pdf_folder_search=search, pdf_folder_index=lines)
        desktop = DesktopSession(Mock(), structured_preview=reader)
        with tempfile.TemporaryDirectory() as directory:
            old, new = (Path(directory).resolve() / name for name in ("old.pdf", "new.pdf"))
            old.write_bytes(b"Overlap: 10 cm")
            new.write_bytes(b"Overlap: 15 cm")
            with patch.object(desktop, "_submit_document_read", side_effect=lambda paths, _, select: select(paths).read()):
                for focus in ("", "overlap"):
                    report = desktop._submit_revision_comparison(old, new, focus)
                    self.assertIn("old.pdf (sayfa 1)", report)
                    self.assertIn("new.pdf (sayfa 1)", report)
                    self.assertIn("Overlap: 10 cm", report)
                    self.assertIn("Overlap: 15 cm", report)
        self.assertEqual((lines.call_count, search.call_count), (2, 2))
        reader.decode.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "real Windows selected-file identity")
    def test_excel_index_nominates_only_validated_cells_in_explicit_folder(self):
        from dataclasses import replace
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from jarvis.document_report import select_workbook_search, WorkbookRowFilter
        from jarvis.file_documents import SourceValue
        from jarvis.file_identity import FileObservationError

        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            folder = root / "books"
            folder.mkdir()
            first, second = folder / "first.xlsx", folder / "second.xlsx"
            first.write_bytes(b"electricity")
            second.write_bytes(b"paint")
            index = root / "document-index.sqlite3"
            calls = []
            def decode(data):
                calls.append(data)
                return (SourceValue("sheet:1:Energy:A1", data.decode()),
                        SourceValue("sheet:1:Energy:B1", "=electricity", "formula"))
            def search(query, mode="use"):
                request = select_workbook_search(folder, query, decode=decode, index_mode=mode)
                return replace(request, index_path=index).read()
            self.assertIn("first.xlsx", search("electricity"))
            self.assertEqual(len(calls), 2)
            calls.clear()
            result = search("electricity")
            self.assertIn("first.xlsx", result)
            self.assertNotIn("second.xlsx", result)
            self.assertNotIn("=electricity", result)
            self.assertEqual(calls, [b"electricity"])
            self.assertIn("1 indeks adayı elendi", result)
            calls.clear()
            second.write_bytes(b"electricity corrected")
            result = search("electricity")
            self.assertIn("second.xlsx", result)
            self.assertEqual(set(calls), {b"electricity", b"electricity corrected"})
            self.assertIn("İndeks temizlendi", search("electricity", "clear"))
            with self.assertRaises(FileObservationError):
                select_workbook_search((first,), "electricity", decode=decode, index_mode="use")
            with self.assertRaises(FileObservationError):
                select_workbook_search(folder, "", decode=decode,
                                       row_filter=WorkbookRowFilter((("Branch", "Bursa"),), "Energy"),
                                       index_mode="use")

            from contextlib import closing
            import sqlite3
            from jarvis.file_changes import select_folder_search, read_folder_search
            from jarvis.file_documents import LocalStructuredPreview

            class WordReader(LocalStructuredPreview):
                def supports(self, path):
                    return path.suffix == ".docx"

            (folder / "third.docx").write_bytes(b"word unique")
            word = select_folder_search(folder, "word", suffix=".docx", index_mode="use",
                                        word_reader=WordReader(lambda _, raw: (
                                            SourceValue("body:block:1:text", raw.decode()),)))
            word.index_path = index
            read_folder_search(word)
            self.assertEqual(len(word.entries), 1)
            search("electricity")
            with closing(sqlite3.connect(index)) as db:
                self.assertEqual(db.execute("SELECT name FROM files ORDER BY name").fetchall(),
                                 [("first.xlsx",), ("second.xlsx",)])
                self.assertEqual(db.execute("SELECT count(*) FROM lex WHERE lex MATCH ?", ("word",)).fetchone()[0], 0)

    def test_selected_workbook_search_shows_cell_and_incomplete_coverage(self):
        from jarvis.file_documents import SourceValue
        from jarvis.file_identity import FileObservationError

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            sources = tuple(root / name for name in ("opaque-a.xlsx", "opaque-b.xlsx", "unselected.xlsx"))
            for index, source in enumerate(sources):
                source.write_bytes(bytes([index]))
            def try_decode(raw):
                if raw == b"\0":
                    return (SourceValue("sheet:1:Energy:D7",
                        "UNRELATED_START " + "Straße " * 30 + "November electricity consumption 137 kWh"),)
                if raw == b"\1":
                    raise FileObservationError("unreadable_fixture")
                self.fail("unselected workbook was decoded")

            decoder = Mock(side_effect=try_decode)
            session = DesktopSession(Mock(), workbook_report_decoder=decoder)
            result = session.selected_file_result = Mock(wraps=session.selected_file_result)
            def configure(origin, *_):
                session._text_origin = origin
                self.assertTrue(session._submit_workbook_search(tuple(map(str, sources[:2])), "electricity"))
                session._requests.put(None)
            session.configure = configure
            with redirect_stdout(StringIO()), patch("jarvis.__main__.brain_decide") as brain:
                self.assertEqual(text_session(ProfilePaths(root / "profile"), perf_counter(),
                                              hub=None, desktop=session), 0)
            brain.assert_not_called()
            self.assertEqual(decoder.call_count, 2)
            result.assert_called_once()
            text = result.call_args.args[0]
            self.assertIn("Energy!D7", text)
            self.assertIn("opaque-a.xlsx", text)
            self.assertIn("electricity consumption 137 kWh", text)
            self.assertNotIn("UNRELATED_START", text)
            self.assertIn("opaque-b.xlsx", text)
            self.assertIn("Kısmi", text)
            self.assertNotIn("unselected.xlsx", text)
            self.assertNotIn(str(root), text)


    @unittest.skipUnless(sys.platform == "win32", "real Windows selected-file identity")
    def test_excel_folder_search_finds_opaque_name_by_cell(self):
        from jarvis.file_documents import SourceValue

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            folder = root / "selected"
            folder.mkdir()
            (folder / "opaque.xlsx").write_bytes(b"A")
            (folder / "other.xlsx").write_bytes(b"B")
            (folder / "not-workbook.csv").write_bytes(b"C")
            (folder / "nested").mkdir()
            (folder / "nested" / "private.xlsx").write_bytes(b"D")
            (root / "outside.xlsx").write_bytes(b"E")

            def decode(raw):
                terms = {b"A": "Elektrik tüketimi: 137 kWh", b"B": "Su tüketimi"}
                return (SourceValue("sheet:1:Energy:D7", terms[raw]),)

            session = DesktopSession(Mock(), workbook_report_decoder=Mock(side_effect=decode))
            result = session.selected_file_result = Mock(wraps=session.selected_file_result)

            def configure(origin, *_):
                session._text_origin = origin
                self.assertTrue(session._submit_workbook_search(str(folder), "Elektrik tüketimi"))
                session._requests.put(None)

            session.configure = configure
            with redirect_stdout(StringIO()), patch("jarvis.__main__.brain_decide") as brain:
                self.assertEqual(text_session(ProfilePaths(root / "profile"), perf_counter(),
                                              hub=None, desktop=session), 0)
            brain.assert_not_called()
            self.assertEqual({c.args[0] for c in session._workbook_report_decoder.call_args_list}, {b"A", b"B"})
            result.assert_called_once()
            output = result.call_args.args[0]
            self.assertIn("opaque.xlsx", output)
            self.assertIn("Energy!D7: Elektrik tüketimi: 137 kWh", output)
            self.assertNotIn("other.xlsx", output)
            self.assertNotIn(str(root), output)


    def test_excel_literal_and_row_search_share_turkish_search_keys(self):
        from jarvis.document_report import WorkbookRowFilter, select_workbook_search
        from jarvis.file_documents import SourceValue

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory).resolve()
            (folder / "sample.xlsx").write_bytes(b"fixture")
            cells = (
                SourceValue("sheet:1:Test:A1", "CİHAZ"),
                SourceValue("sheet:1:Test:B1", "ÖLÇÜM BİRİMİ"),
                SourceValue("sheet:1:Test:A2", "ELEKTRİK"),
                SourceValue("sheet:1:Test:B2", "137 kWh"),
                SourceValue("sheet:1:Test:A3", "ß" * 65 + " ELEKTRI\u0307K " + "y" * 65),
            )
            decode = lambda _: cells
            literal = select_workbook_search(folder, "elektrik", decode=decode).read()
            self.assertIn("Test!A2: ELEKTRİK", literal)
            self.assertIn("ELEKTRI\u0307K", literal)
            filtered = select_workbook_search(folder, "", decode=decode, row_filter=WorkbookRowFilter(
                (("cihaz", "elektrik"),), "ölçüm birimi")).read()
            self.assertIn("Test!B2: 137 kWh", filtered)
            with self.assertRaisesRegex(ValueError, "invalid_workbook_row_filter"):
                WorkbookRowFilter((("CİHAZ", "elektrik"), ("cihaz", "su")), "ölçüm birimi")


    def test_excel_exact_row_filter_distinguishes_dotted_and_dotless_codes(self):
        from jarvis.document_report import WorkbookRowFilter, select_workbook_search
        from jarvis.file_documents import SourceValue

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory).resolve()
            (folder / "sample.xlsx").write_bytes(b"fixture")
            cells = tuple(SourceValue(f"sheet:1:Test:{column}{line}", value)
                          for line, row in enumerate((("KOD", "MİKTAR"), ("KIR", "10"), ("KI\u0307R", "99")), 1)
                          for column, value in zip("AB", row, strict=True))
            for code, match, other in (("KIR", "B2: 10", "B3: 99"), ("kir", "B3: 99", "B2: 10")):
                with self.subTest(code=code):
                    result = select_workbook_search(folder, "", decode=lambda _: cells,
                        row_filter=WorkbookRowFilter((("kod", code),), "miktar")).read()
                    self.assertIn(f"Test!{match}", result)
                    self.assertNotIn(f"Test!{other}", result)

    def test_excel_search_shows_each_matching_file_before_extra_cells(self):
        from jarvis.document_report import select_workbook_search
        from jarvis.file_documents import SourceValue

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory).resolve()
            (folder / "a.xlsx").write_bytes(b"A")
            (folder / "b.xlsx").write_bytes(b"B")
            (folder / "no-match.xlsx").write_bytes(b"C")

            def decode(raw):
                if raw == b"A":
                    return tuple(SourceValue(f"sheet:1:Ocak:A{i}", f"elektrik {i} kWh")
                                 for i in range(1, 14))
                if raw == b"B":
                    return (SourceValue("sheet:1:Şubat:C8", "elektrik 137 kWh"),)
                return (SourceValue("sheet:1:Mart:D7", "su 19 m³"),)

            notice = select_workbook_search(folder, "elektrik", decode=decode).read()
            self.assertIn("2 dosyada eşleşme", notice)
            self.assertIn("[1] a.xlsx · Ocak!A1: elektrik 1 kWh", notice)
            self.assertIn("[2] b.xlsx · Şubat!C8: elektrik 137 kWh", notice)
            self.assertLess(notice.index("Şubat!C8"), notice.index("Ocak!A2"))
            self.assertNotIn("no-match.xlsx", notice)
            self.assertIn("14 eşleşmeden 12", notice)


    @unittest.skipUnless(sys.platform == "win32", "real Windows selected-file identity")
    def test_excel_row_filters_keep_proof_on_one_row_and_report_missing_cells(self):
        from jarvis.document_report import WorkbookRowFilter
        from jarvis.file_documents import SourceValue

        def cells(*rows):
            return tuple(SourceValue(f"sheet:1:Energy:{col}{line}", value)
                         for line, row in enumerate((("Ay", "Şube", "Kayıt", "Birim", "Değer"), *rows), 1)
                         for col, value in zip("ABCDE", row, strict=True) if value is not None)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            folder = root / "selected"
            folder.mkdir()
            for raw in ("a", "b", "c", "d"):
                (folder / f"{raw}.xlsx").write_bytes(raw.encode())
            examples = {
                b"a": cells(("Şubat", "Bursa", "Gerçek", "kWh", "137")),
                b"b": cells(("Şubat", "Bursa", "Tahmin", "kWh", "499"),
                            ("Şubat", "Ankara", "Gerçek", "kWh", "625")),
                b"c": cells(("Şubat", None, "Gerçek", "kWh", "161")),
                b"d": cells(("Şubat", "Bursa", "Gerçek", "kWh", "82")),
            }
            session = DesktopSession(Mock(), workbook_report_decoder=examples.__getitem__)
            result = session.selected_file_result = Mock(wraps=session.selected_file_result)
            filters = WorkbookRowFilter((("Ay", "Şubat"), ("Şube", "Bursa"),
                                         ("Kayıt", "Gerçek"), ("Birim", "kWh")), "Değer")

            def configure(origin, *_):
                session._text_origin = origin
                self.assertTrue(session._submit_workbook_search(str(folder), "", row_filter=filters))
                session._requests.put(None)

            session.configure = configure
            with redirect_stdout(StringIO()), patch("jarvis.__main__.brain_decide") as brain:
                self.assertEqual(text_session(ProfilePaths(root / "profile"), perf_counter(),
                                              hub=None, desktop=session), 0)
            brain.assert_not_called()
            result.assert_called_once()
            output = result.call_args.args[0]
            self.assertIn("a.xlsx · Energy!E2: 137", output)
            self.assertIn("d.xlsx · Energy!E2: 82", output)
            self.assertIn("c.xlsx: sütun veya satır kanıtı eksik", output)
            self.assertIn("Kısmi", output)
            self.assertNotIn("b.xlsx", output)
            self.assertNotIn("161", output)
            self.assertIn('Energy!A2: "Şubat"', output)
            self.assertIn('Energy!B2: "Bursa"', output)
            self.assertIn('Energy!C2: "Gerçek"', output)
            self.assertIn('Energy!D2: "kWh"', output)
            self.assertIn("Birden fazla aday", output)


    @unittest.skipUnless(sys.platform == "win32", "real Windows desktop route")
    def test_workbook_model_draft_cannot_start_a_file_read(self):
        from jarvis.providers.provider import ModelAccess, ModelClass, ModelReply, ModelRoute, ProviderBinding, ProviderHub

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            calls = []

            class Adapter:
                async def generate(self, route, call, *, credential):
                    calls.append(call)
                    return ModelReply(route.model_id, '{"output":"Değer","filters":{"Ay":"Şubat","Şube":"Bursa"}}')

            route = ModelRoute("gemini", "gemini-3.5-flash-lite", ModelAccess.FREE_REMOTE)
            hub = ProviderHub((ProviderBinding(route, Adapter(), (ModelClass.BRAIN,)),))
            decoder = Mock()
            session = DesktopSession(Mock(), workbook_report_decoder=decoder)
            result = session.workbook_draft_result = Mock()
            example = "Şubat ayının Bursa şubesindeki değerini göster."

            def configure(origin, *_):
                session._text_origin = origin
                submit = getattr(session, "_submit_workbook_draft", lambda *_: False)
                self.assertTrue(submit(example))
                session._requests.put(None)

            session.configure = configure
            with redirect_stdout(StringIO()), patch("jarvis.__main__.brain_decide") as brain, patch(
                    "jarvis.providers.provider.ProfileSecrets.read", return_value="fixture-key"):
                self.assertEqual(text_session(ProfilePaths(root / "profile"), perf_counter(),
                                              hub=hub, route=route, desktop=session), 0)
            brain.assert_not_called()
            decoder.assert_not_called()
            assert len(calls) == 1
            self.assertEqual(calls[0].messages[1].text, example)
            self.assertIsNone(calls[0].request.text)
            result.assert_called_once()
            review = result.call_args.args[0]
            self.assertEqual(review.conditions, (("Ay", "Şubat"), ("Şube", "Bursa")))
            self.assertEqual(review.result_column, "Değer")


    def test_workbook_draft_refuses_unknown_scope_and_local_only_never_calls_remote(self):
        from asyncio import run
        from jarvis.document_discovery import draft_workbook_filter
        from jarvis.providers.provider import ModelAccess, ModelClass, ModelReply, ModelRoute, ProviderBinding, ProviderHub

        with tempfile.TemporaryDirectory() as directory:
            profile = ProfilePaths(Path(directory).resolve() / "test")
            origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.UI)
            request = origin.create(uuid4().hex, datetime.now(timezone.utc),
                                    ui=UIInput("document.workbook_filter_draft"))
            calls = []

            class Adapter:
                async def generate(self, route, call, *, credential):
                    calls.append(call)
                    return ModelReply(route.model_id, '{"output":null,"filters":{}}')

            gemini = ModelRoute("gemini", "gemini-3.5-flash-lite", ModelAccess.FREE_REMOTE)
            local = ModelRoute("llama.cpp", "local-fixture", ModelAccess.LOCAL)
            hub = ProviderHub((ProviderBinding(gemini, Adapter(), (ModelClass.BRAIN,)),))
            query = "Bu deponun miktarını bul."
            with patch("jarvis.providers.provider.ProfileSecrets.read", return_value="fixture-key"):
                self.assertIsNone(run(draft_workbook_filter(hub, profile, local, request, query)))
                self.assertEqual(calls, [])
                self.assertIsNone(run(draft_workbook_filter(hub, profile, gemini, request, query)))
            self.assertEqual(len(calls), 1)


    def test_excel_relative_month_draft_binds_calendar_year_locally(self):
        from asyncio import run
        from jarvis.document_discovery import draft_workbook_filter
        from jarvis.providers.provider import ModelAccess, ModelClass, ModelReply, ModelRoute, ProviderBinding, ProviderHub

        with tempfile.TemporaryDirectory() as directory:
            profile = ProfilePaths(Path(directory).resolve() / "test")
            origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.UI)
            request = origin.create(uuid4().hex, datetime(2027, 1, 15, 12, tzinfo=timezone.utc),
                                    ui=UIInput("document.workbook_filter_draft"))
            calls = []
            replies = iter((
                '{"output":"Miktar","filters":{"Şube":"Bursa"},"period":"previous_month"}',
                '{"output":"Miktar","filters":{"Dönem":"2026-01"},"period":"previous_month"}',
                '{"output":"Miktar","filters":{"YIL":"2027"},"period":"previous_month"}',
                '{"output":"Miktar","filters":{"TARİH":"2027-01-01"},"period":"current_month"}',
                '{"output":"Miktar","filters":{"YIL":"2027"},"period":null}',
            ))

            class Adapter:
                async def generate(self, route, call, *, credential):
                    calls.append(call)
                    return ModelReply(route.model_id, next(replies))

            gemini = ModelRoute("gemini", "gemini-3.5-flash-lite", ModelAccess.FREE_REMOTE)
            hub = ProviderHub((ProviderBinding(gemini, Adapter(), (ModelClass.BRAIN,)),))
            query = "Bursa için geçen ayın miktarını bul."
            with patch("jarvis.providers.provider.ProfileSecrets.read", return_value="fixture-key"):
                draft = run(draft_workbook_filter(hub, profile, gemini, request, query))
                self.assertIsNotNone(draft)
                self.assertEqual(draft.conditions, (("Şube", "Bursa"), ("Dönem", "2026-12")))
                for blocked in ("Dönem", "YIL", "TARİH"):
                    with self.subTest(blocked=blocked):
                        self.assertIsNone(run(draft_workbook_filter(hub, profile, gemini, request, query)))
                explicit_query = "2027 yılı için miktarı bul."
                explicit = run(draft_workbook_filter(hub, profile, gemini, request, explicit_query))
                self.assertEqual(explicit.conditions, (("YIL", "2027"),))
            for call, sent in zip(calls, (query, query, query, query, explicit_query), strict=True):
                self.assertEqual(call.messages[1].text, sent)
                self.assertNotIn("2026-12", call.messages[0].text)

            from jarvis.document_report import select_workbook_search
            from jarvis.file_documents import SourceValue

            table = profile.root.parent / "synthetic.xlsx"
            table.write_bytes(b"fixture")
            rows = (("Dönem", "Şube", "Miktar"), ("2025-12", "Bursa", "91"),
                    ("2026-12", "Bursa", "27"), ("2027-01", "Bursa", "39"))
            decoded = tuple(SourceValue(f"sheet:1:Kayıt:{col}{number}", value)
                            for number, row in enumerate(rows, 1)
                            for col, value in zip("ABC", row, strict=True))
            result = select_workbook_search(table.parent, "", decode=lambda _: decoded, row_filter=draft).read()
            self.assertIn("Kayıt!C3: 27", result)
            self.assertNotIn("Kayıt!C2", result)
            self.assertNotIn("Kayıt!C4", result)


    @unittest.skipUnless(sys.platform == "win32", "real Windows selected-file identity")
    def test_selected_summary_uses_typed_read_and_local_provider_only(self):
        from jarvis.file_documents import LocalStructuredPreview, SourceValue
        from jarvis.providers.provider import ModelAccess, ModelClass, ModelReply, ModelRoute, ProviderBinding, ProviderHub

        for access, literal in ((ModelAccess.LOCAL, False), (ModelAccess.FREE_REMOTE, False),
                                (ModelAccess.LOCAL, True), (ModelAccess.FREE_REMOTE, True)):
            with self.subTest(access=access, literal=literal), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                path = root / "test.pdf"
                path.write_bytes(b"GENERATED")
                source_text = "Do not use a 15 cm overlap unless the surface is dry."
                decode = Mock(return_value=(SourceValue("page:2", source_text),))
                calls = []
                class Adapter:
                    async def generate(self, route, call, *, credential):
                        calls.append(call)
                        return ModelReply(route.model_id, '{"matches":[{"id":1,"quote":"use a 15 cm overlap"}]}')
                route = ModelRoute("fixture", "summary-model", access)
                hub = ProviderHub((ProviderBinding(route, Adapter(), (ModelClass.RESEARCH,)),))
                session = DesktopSession(Mock(), structured_preview=LocalStructuredPreview(decode))
                result = session.document_summary_result = Mock(wraps=session.document_summary_result)

                def configure(origin, *_):
                    session._text_origin = origin
                    self.assertTrue(session._submit_document_summary(path, focus='15 cm overlap' if literal else 'Yalıtım ölçüsünü göster.'))
                    session._requests.put(None)

                session.configure = configure
                with redirect_stdout(StringIO()), patch("jarvis.__main__.brain_decide") as brain:
                    self.assertEqual(text_session(ProfilePaths(root / "profile"), perf_counter(),
                                                  hub=hub, route=route, desktop=session), 0)
                brain.assert_not_called()
                result.assert_called_once()
                if literal:
                    decode.assert_called_once()
                    self.assertFalse(calls)
                    self.assertIn(f"Sayfa 2: {source_text}", result.call_args.args[0])
                    self.assertIn("Model kullan\u0131lmad\u0131", result.call_args.args[0])
                elif access is ModelAccess.LOCAL:
                    decode.assert_called_once()
                    self.assertEqual(len(calls), 1)
                    self.assertIn('Yalıtım ölçüsünü göster.', calls[0].messages[1].text)
                    self.assertIsNone(calls[0].request.text)
                    self.assertIn(f"Sayfa 2: {source_text}", result.call_args.args[0])
                    self.assertNotIn("Sayfa 2: use a 15 cm overlap", result.call_args.args[0])
                else:
                    decode.assert_called_once()
                    self.assertFalse(calls)
                    self.assertIsNone(result.call_args.args[0])

    @unittest.skipUnless(sys.platform == "win32", "real Windows selected-file identity")
    def test_word_summary_shows_adjacent_original_condition_without_crossing_table(self):
        from jarvis.file_documents import LocalStructuredPreview, SourceValue

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "terms.docx"
            path.write_bytes(b"GENERATED")
            rows = (
                SourceValue("body:block:1:paragraph", "The contract price applies as follows."),
                SourceValue("body:block:2:paragraph", "Installation is included in the contract price."),
                SourceValue("body:block:3:paragraph", "Maintenance is not included."),
                SourceValue("body:block:4:row:1:column:1", "UNRELATED TABLE"),
                SourceValue("body:block:5:paragraph", "UNRELATED CLAUSE"),
            )
            class WordReader(LocalStructuredPreview):
                def supports(self, file):
                    return Path(file).suffix == ".docx"

            session = DesktopSession(Mock(), structured_preview=WordReader(lambda *_: rows))
            result = session.document_summary_result = Mock(wraps=session.document_summary_result)

            def configure(origin, *_):
                session._text_origin = origin
                self.assertTrue(session._submit_document_summary(path, focus="installation"))
                session._requests.put(None)

            session.configure = configure
            with redirect_stdout(StringIO()):
                self.assertEqual(text_session(ProfilePaths(root / "profile"), perf_counter(),
                                              hub=None, route=None, desktop=session), 0)
            result.assert_called_once()
            preview = result.call_args.args[0]
            self.assertIn("Belge b\u00f6l\u00fcm\u00fc 2: Installation is included", preview)
            self.assertIn("Belge b\u00f6l\u00fcm\u00fc 3 (ba\u011flam): Maintenance is not included.", preview)
            self.assertNotIn("UNRELATED", preview)
            self.assertEqual(path.read_bytes(), b"GENERATED")

    @unittest.skipUnless(sys.platform == "win32", "real Windows selected-file identity")
    def test_structured_isolation_refusal_is_reported_without_source_or_success(self):
        from jarvis.file_documents import DocumentIsolationUnavailable, LocalStructuredPreview
        from jarvis.file_identity import FileObservationError

        for error, isolated in ((DocumentIsolationUnavailable, True), (FileObservationError, False)):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                path = root / "test.pdf"
                path.write_bytes(b"SYNTHETIC_PRIVATE_TEXT")

                def decode(*_):
                    raise error("DETAIL_MUST_NOT_APPEAR")

                session = DesktopSession(Mock(), structured_preview=LocalStructuredPreview(decode))
                notice = session.notice = Mock(wraps=session.notice)
                result = session.selected_file_result = Mock(wraps=session.selected_file_result)

                def configure(origin, *_):
                    session._text_origin = origin
                    self.assertTrue(session._submit_selected_file(path))
                    session._requests.put(None)

                session.configure = configure
                with redirect_stdout(StringIO()), patch("jarvis.__main__.brain_decide") as brain:
                    self.assertEqual(text_session(ProfilePaths(root / "profile"), perf_counter(),
                                                  hub=None, desktop=session), 0)
                result.assert_called_once_with(None)
                if isolated:
                    notice.assert_called_once_with(
                        "Ağ yalıtımı doğrulanamadı. Belge açılmadı; belge oturumu kapatıldı.")
                else:
                    notice.assert_not_called()
                brain.assert_not_called()
                self.assertEqual(path.read_bytes(), b"SYNTHETIC_PRIVATE_TEXT")

    @unittest.skipUnless(sys.platform == "win32", "real Windows document output")
    def test_workbook_csv_export_reuses_existing_admission_and_observed_reopen(self):
        import csv
        from tkinter import Tk, filedialog, simpledialog
        from jarvis.documents.structured_documents import StructuredLimits, decode_structured
        try:
            from openpyxl import Workbook
        except ImportError:
            self.skipTest("run with existing documents extra")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source, target = root / "meter.xlsx", root / "meter.csv"
            book = Workbook()
            table = book.active
            table.title = "Energy"
            table.append(["Code", "Amount"])
            table.append(["0012", -2.5])
            book.create_sheet("Other").append(["not selected"])
            book.save(source)
            book.close()
            original = source.read_bytes()

            def decode(raw):
                limits = StructuredLimits(4_000_000, 256, 8192, 65536, 5)
                return decode_structured(raw, ".xlsx", limits)[0]

            normal = DesktopSession(Mock())
            self.assertIsNone(normal._observe_document_export(source, sheet="Energy"))
            window = Tk()
            window.withdraw()
            session = DesktopSession(window, workbook_report_decoder=decode)
            profile = ProfilePaths(root / "profile")
            conversation = Memory(profile).create_conversation(datetime.now(timezone.utc))
            expected = [["Code", "Amount"], ["0012", "-2.5"]]
            step, errors = "export", []
            deadline = perf_counter() + 10

            def poll():
                nonlocal step
                try:
                    self.assertLess(perf_counter(), deadline, step)
                    view = session.view
                    if view is not None:
                        if step == "export" and not view.document_export.instate(["disabled"]):
                            step = "save"
                            view.document_export.invoke()
                        elif step == "save" and target.is_file() and not view.last_output.instate(["disabled"]):
                            with target.open(encoding="utf-8", newline="") as result:
                                self.assertEqual(list(csv.reader(result)), expected)
                            step = "reopen"
                            view.last_output.invoke()
                        elif step == "reopen" and "CSV dosyas\u0131 yeniden okunarak do\u011fruland\u0131." in view.history.get("1.0", "end"):
                            step = "done"
                            session._detach()
                            return
                    window.after(20, poll)
                except Exception as error:
                    errors.append(error)
                    session._detach()

            with (patch.object(filedialog, "askopenfilename", return_value=str(source)) as pick,
                  patch.object(simpledialog, "askstring", return_value="Energy") as prompt,
                  patch.object(filedialog, "asksaveasfilename", return_value=str(target)) as save,
                  patch("jarvis.__main__.brain_decide") as brain):
                window.after(10, poll)
                code = session.run(lambda desktop: text_session(
                    profile, perf_counter(), hub=None, desktop=desktop, conversation_id=conversation))
            if errors:
                raise errors[0]
            self.assertEqual((code, step), (0, "done"))
            pick.assert_called_once()
            prompt.assert_called_once()
            self.assertEqual(save.call_args.kwargs["defaultextension"], ".csv")
            brain.assert_not_called()
            self.assertEqual(source.read_bytes(), original)

    def test_only_current_user_selection_is_read_and_preview_never_persists(self):
        marker = "SYNTHETIC_PRIVATE_19734857"
        for mode in ("valid", "cancel", "stale", "oversized", "structured"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                parent = Path(directory).resolve()
                target = parent / ("test.pdf" if mode == "structured" else "test.txt")
                target.write_bytes(marker.encode() if mode != "oversized" else b"x" * 100000)
                profile = ProfilePaths(parent / "profile")
                conversation = Memory(profile).create_conversation(datetime.now(timezone.utc))
                session = DesktopSession(Mock())
                session.selected_file_result = Mock(wraps=session.selected_file_result)

                def configure(origin, *_):
                    session._text_origin = origin
                    self.assertEqual(session._submit_selected_file("" if mode == "cancel" else str(target)),
                                     mode not in ("cancel", "structured"))
                    if mode == "stale":
                        replacement = parent / "replacement.txt"
                        replacement.write_text(marker, encoding="utf-8")
                        replacement.replace(target)
                    session._requests.put(None)

                session.configure = configure
                with (redirect_stdout(StringIO()) as stdout,
                      patch("jarvis.__main__.brain_decide") as brain):
                    self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=session,
                                                  conversation_id=conversation), 0)
                brain.assert_not_called()
                if mode in ("cancel", "structured"):
                    session.selected_file_result.assert_not_called()
                else:
                    session.selected_file_result.assert_called_once_with(marker if mode == "valid" else None)
                self.assertNotIn(marker, stdout.getvalue())
                for entry in profile.root.rglob("*"):
                    if entry.is_file():
                        self.assertNotIn(marker.encode(), entry.read_bytes())
                        self.assertNotIn(str(target).encode(), entry.read_bytes())

    def test_document_picker_explains_closed_structured_formats_without_reading(self):
        session = DesktopSession(Mock())
        session.notice = Mock()
        for suffix in (".pdf", ".DOCX", ".xlsx", ".png"):
            with self.subTest(suffix=suffix):
                path = f"private-fixture{suffix}"
                session.notice.reset_mock()
                with patch("jarvis.windows_file_handles.observe_read_candidate") as observe:
                    self.assertFalse(session._submit_selected_file(path))
                observe.assert_not_called()
                self.assertTrue(session._requests.empty())
                session.notice.assert_called_once()
                text = session.notice.call_args.args[0]
                self.assertIn("TXT, MD veya CSV", text)
                self.assertNotIn(path, text)

    @unittest.skipUnless(sys.platform == "win32", "selected Windows document")
    def test_opt_in_structured_preview_reuses_typed_read_without_persistence(self):
        from jarvis import file_documents
        self.assertTrue(hasattr(file_documents, "LocalStructuredPreview"),
                        "structured preview is not wired")
        from jarvis.file_documents import LocalStructuredPreview, SourceValue

        for suffix, location in ((".pdf", "page:2"), (".xlsx", "Energy!D7")):
            for mode in ("valid", "stale", "bad_result"):
                with self.subTest(suffix=suffix, mode=mode), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory).resolve()
                    profile = ProfilePaths(root / "profile")
                    target = root / ("fixture" + suffix)
                    data = b"synthetic-private-81394"
                    target.write_bytes(data)
                    session_id = Memory(profile).create_conversation(datetime.now(timezone.utc))
                    calls = []
                    def decode(kind, raw):
                        self.assertEqual((kind, raw), (suffix, data))
                        calls.append(kind)
                        return (SourceValue(location if mode != "bad_result" else ("bad" + chr(10) + "label"),
                                            raw.decode()),)

                    session = DesktopSession(Mock(), structured_preview=LocalStructuredPreview(decode))
                    session.selected_file_result = Mock(wraps=session.selected_file_result)

                    def configure(origin, *_):
                        session._text_origin = origin
                        self.assertTrue(session._submit_selected_file(str(target)))
                        if mode == "stale":
                            target.rename(root / "old")
                            target.write_bytes(data)
                        session._requests.put(None)

                    session.configure = configure
                    with (redirect_stdout(StringIO()) as stdout,
                          patch("jarvis.__main__.brain_decide") as brain):
                        self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=session,
                                                      conversation_id=session_id), 0)
                    brain.assert_not_called()
                    self.assertEqual(calls, [] if mode == "stale" else [suffix])
                    session.selected_file_result.assert_called_once_with(
                        f"{location}: {data.decode()}" if mode == "valid" else None)
                    self.assertEqual(target.read_bytes(), data)
                    self.assertNotIn(data.decode(), stdout.getvalue())
                    for entry in profile.root.rglob("*"):
                        if entry.is_file():
                            self.assertNotIn(data, entry.read_bytes())
                            self.assertNotIn(str(target).encode(), entry.read_bytes())

    @unittest.skipUnless(sys.platform == "win32", "verified Windows report output")
    def test_workbook_comparison_reuses_existing_preview_save_and_reopen(self):
        import json
        from jarvis import document_report as reports
        from jarvis.file_documents import SourceValue
        from jarvis.file_identity import FileObservationError

        self.assertTrue(hasattr(reports, "select_workbook_comparison"),
                        "Excel comparison does not use the shared report flow")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            sources = (root / "first.xlsx", root / "second.xlsx", root / "bad.xlsx")
            for source, blob in zip(sources, (b"fixture-first", b"fixture-second", b"bad"), strict=True):
                source.write_bytes(blob)
            calls = []

            def decode(raw):
                calls.append(raw)
                if raw == b"bad":
                    raise FileObservationError("unreadable_workbook")
                first = raw == b"fixture-first"
                pairs = (("A1", "key"), ("B1", "total"), ("A2", "BOOK"),
                         ("B2", "10" if first else "20"))
                return tuple(SourceValue("sheet:2:Sales:" + cell, value,
                                         "number" if cell == "B2" else "text") for cell, value in pairs)

            selection = reports.select_workbook_comparison(tuple(sources), "Sales", "key", "total", decode=decode)
            read = reports.CsvReportRead(selection)
            self.assertIn("BOOK", reports.read_csv_report_preview(read))
            self.assertEqual(calls, [b"fixture-first", b"fixture-second", b"bad"])
            output = root / "comparison.json"
            binding = reports.select_csv_report_destination(output, read.preview)
            self.assertEqual(reports.save_csv_report(binding, admit=lambda path: path == str(output)), str(output))
            self.assertFalse(json.loads(output.read_bytes())["complete"])
            self.assertEqual(reports.read_saved_csv_report(binding.observed), read.preview.text)
            sources[0].rename(root / "prior.xlsx")
            sources[0].write_bytes(b"fixture-first")
            stale = root / "stale.json"
            binding = reports.select_csv_report_destination(stale, read.preview)
            with self.assertRaisesRegex(FileObservationError, "csv_report_sources_changed"):
                reports.save_csv_report(binding, admit=lambda _: self.fail("stale report reached effect fence"))
            self.assertFalse(stale.exists())

    def test_csv_report_uses_real_session_locally_without_saving(self):
        for mode in ("partial", "stale", "cancel", "structured"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                parent = Path(directory).resolve()
                group = "PRIVATE_GROUP_39273"
                a, b = parent/"a.csv", parent/"b.csv"
                a.write_text(f"team,amount\n{group},0.1\n", encoding="utf-8")
                b.write_text(f"team,amount\n{group},0.2\nB,NaN\n", encoding="utf-8")
                profile = ProfilePaths(parent/"profile")
                conversation = Memory(profile).create_conversation(datetime.now(timezone.utc))
                session = DesktopSession(Mock())
                session.csv_report_result = Mock(wraps=session.csv_report_result)

                def configure(origin, *_):
                    session._text_origin = origin
                    paths = () if mode == "cancel" else (a, parent/"other.xlsx") if mode == "structured" else (a,b)
                    self.assertEqual(session._submit_csv_report(paths, "team", "amount"),
                                     mode in ("partial", "stale"))
                    if mode == "stale":
                        b.rename(parent/"original.csv")
                        b.write_text(f"team,amount\n{group},99\n", encoding="utf-8")
                    session._requests.put(None)

                session.configure = configure
                with (redirect_stdout(StringIO()) as stdout,
                      patch("jarvis.__main__.brain_decide") as brain):
                    self.assertEqual(text_session(profile, perf_counter(), hub=None,
                                                  desktop=session, conversation_id=conversation), 0)
                brain.assert_not_called()
                if mode in ("partial", "stale"):
                    session.csv_report_result.assert_called_once()
                    preview = session.csv_report_result.call_args.args[0]
                    self.assertIn(group, preview)
                    self.assertIn("3/10" if mode == "partial" else "1/10", preview)
                    self.assertIn("b.csv", preview)
                    self.assertNotIn("99", preview)
                else:
                    session.csv_report_result.assert_not_called()
                self.assertNotIn(group, stdout.getvalue())
                self.assertFalse(tuple(parent.glob("*.json")))
                for entry in profile.root.rglob("*"):
                    if entry.is_file():
                        self.assertNotIn(group.encode(), entry.read_bytes())
                        self.assertNotIn(str(a).encode(), entry.read_bytes())

    @unittest.skipUnless(sys.platform == "win32", "real Windows report output")
    def test_csv_save_checks_preview_sources_and_creates_only_new_file(self):
        import json
        for mode in ("saved", "changed", "collision", "cancel", "invalid_next"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                parent = Path(directory).resolve()
                data = (b"team,amount\nPRIVATE_GROUP,0.1\n", b"team,amount\nPRIVATE_GROUP,0.2\n")
                paths = (parent/"a.csv", parent/"b.csv")
                target = parent/"report.json"
                for path, raw in zip(paths, data, strict=True):
                    path.write_bytes(raw)
                profile = ProfilePaths(parent/"profile")
                conversation = Memory(profile).create_conversation(datetime.now(timezone.utc))
                session = DesktopSession(Mock())

                def configure(origin, *_):
                    session._text_origin = origin
                    self.assertTrue(session._submit_csv_report(paths, "team", "amount"))

                def preview(value, *, preview=None):
                    session._consume("csv_report_result", (value, preview))
                    self.assertIn("3/10", value)
                    if mode == "changed":
                        paths[1].write_bytes(b"team,amount\nPRIVATE_GROUP,99\n")
                    if mode == "collision":
                        target.write_bytes(b"keep")
                    if mode == "invalid_next":
                        self.assertFalse(session._submit_csv_combine((paths[0], parent / "other.xlsx")))
                    self.assertEqual(session._submit_csv_save("" if mode == "cancel" else target),
                                     mode not in ("cancel", "invalid_next"))
                    session._requests.put(None)

                session.configure = configure
                session.csv_report_result = preview
                with (redirect_stdout(StringIO()) as stdout,
                      patch("jarvis.__main__.brain_decide") as brain):
                    self.assertEqual(text_session(profile, perf_counter(), hub=None,
                                                  desktop=session, conversation_id=conversation), 0)
                brain.assert_not_called()
                if mode == "saved":
                    report = json.loads(target.read_bytes())
                    self.assertEqual(report["groups"][0]["total"],
                                     {"numerator": "3", "denominator": "10"})
                elif mode == "collision":
                    self.assertEqual(target.read_bytes(), b"keep")
                else:
                    self.assertFalse(target.exists())
                self.assertEqual(paths[0].read_bytes(), data[0])
                self.assertEqual("CSV raporu yeni dosyaya kaydedildi" in stdout.getvalue(), mode == "saved")
                self.assertNotIn("PRIVATE_GROUP", stdout.getvalue())
                for entry in profile.root.rglob("*"):
                    if entry.is_file():
                        self.assertNotIn(b"PRIVATE_GROUP", entry.read_bytes())
                        self.assertNotIn(str(target).encode(), entry.read_bytes())

    @unittest.skipUnless(sys.platform == "win32", "Windows CSV comparison delivery")
    def test_csv_compare_keeps_conflicting_versions_and_reopens_exact_report(self):
        import json
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory).resolve()
            older, newer = parent/"older.csv", parent/"newer.csv"
            older.write_bytes(b"id,price\nPRIVATE_KEY,10\nSTABLE_KEY,30\n")
            newer.write_bytes(b"price,id\n20,PRIVATE_KEY\n30,STABLE_KEY\n")
            target = parent/"comparison.json"
            profile = ProfilePaths(parent/"profile")
            session = DesktopSession(Mock())

            def configure(origin, *_):
                session._text_origin = origin
                self.assertTrue(session._submit_csv_comparison((older, newer), "id", "price"))

            def preview(value, *, preview=None):
                session._consume("csv_report_result", (value, preview))
                self.assertIn("1 farklı değer grubu", value)
                for item in ("PRIVATE_KEY", "10", "20", "[1]", "[2]"):
                    self.assertIn(item, value)
                self.assertTrue(session._submit_csv_save(target))
                session._requests.put(None)

            session.configure = configure
            session.csv_report_result = preview
            with redirect_stdout(StringIO()) as stdout, patch("jarvis.__main__.brain_decide") as brain:
                self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=session), 0)
            brain.assert_not_called()
            self.assertNotIn("PRIVATE_KEY", stdout.getvalue())
            report = json.loads(target.read_bytes())
            self.assertEqual(report["kind"], "keyed_comparison")
            self.assertTrue(report["complete"])
            self.assertEqual(len(report["sources"]), 2)
            self.assertEqual(len(report["groups"]), 2)
            conflict = report["groups"][0]
            self.assertTrue(conflict["conflicting"])
            self.assertEqual(conflict["key"], "PRIVATE_KEY")
            self.assertEqual([(row["value"]["text"], row["value"]["location"]) for row in conflict["rows"]],
                             [("10", "record:2:column:2"), ("20", "record:2:column:1")])
            self.assertFalse(report["groups"][1]["conflicting"])
            for entry in profile.root.rglob("*"):
                if entry.is_file():
                    self.assertNotIn(b"PRIVATE_KEY", entry.read_bytes())

    def test_csv_combine_preserves_source_rows_and_discloses_partial_output(self):
        import json
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory).resolve()
            first, second, wrong = (parent / name for name in ("first.csv", "second.csv", "wrong.csv"))
            first.write_bytes(b"id,price\nPRIVATE_ROW,10\nUNEVEN\n")
            second.write_bytes(b"price,id\n20,PRIVATE_ROW\n")
            wrong.write_bytes(b"id,other\nIGNORE,30\n")
            target = parent / "combined.json"
            profile = ProfilePaths(parent / "profile")
            session = DesktopSession(Mock())

            def configure(origin, *_):
                session._text_origin = origin
                self.assertTrue(session._submit_csv_combine((first, second, wrong)))

            def preview(value, *, preview=None):
                session._consume("csv_report_result", (value, preview))
                self.assertIn("2 satır, 2 sütun", value)
                self.assertIn("Kısmi", value)
                self.assertNotIn("PRIVATE_ROW", value)
                self.assertTrue(session._submit_csv_save(target))
                session._requests.put(None)

            session.configure = configure
            session.csv_report_result = preview
            with redirect_stdout(StringIO()) as stdout, patch("jarvis.__main__.brain_decide") as brain:
                self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=session), 0)
            brain.assert_not_called()
            self.assertNotIn("PRIVATE_ROW", stdout.getvalue())
            report = json.loads(target.read_bytes())
            self.assertEqual(report["kind"], "combined_csv")
            self.assertFalse(report["complete"])
            self.assertEqual(report["columns"], ["id", "price"])
            self.assertEqual([[cell["text"] for cell in row["cells"]] for row in report["rows"]],
                             [["PRIVATE_ROW", "10"], ["PRIVATE_ROW", "20"]])
            self.assertEqual([cell["location"] for cell in report["rows"][1]["cells"]],
                             ["record:2:column:2", "record:2:column:1"])
            self.assertEqual([row["reason"] for row in report["problems"]],
                             ["ragged_record", "mismatched_headers"])
            self.assertEqual(second.read_bytes(), b"price,id\n20,PRIVATE_ROW\n")

    def test_last_csv_output_requires_verified_identity_and_integrity(self):
        from queue import Empty
        for mode in ("same_file", "modified", "replaced"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                parent = Path(directory).resolve()
                older, newer = parent/"one.csv", parent/"two.csv"
                older.write_bytes(b"id,price\nONE,1\n")
                newer.write_bytes(b"id,price\nTWO,2\n")
                target = parent/"report.json"
                profile = ProfilePaths(parent/"profile")
                session = DesktopSession(Mock())

                def configure(origin, *_):
                    session._text_origin = origin
                    self.assertTrue(session._submit_csv_combine((older, newer)))

                def preview(value, *, preview=None):
                    session._consume("csv_report_result", (value, preview))
                    self.assertTrue(session._submit_csv_save(target))

                def verified(saved, *, ticket):
                    session._consume("verified_output", (saved, ticket))
                    session._busy = False
                    payload = target.read_bytes()
                    if mode == "modified":
                        target.write_bytes(payload + b" ")
                    elif mode == "replaced":
                        other = target.with_name("replacement.json")
                        other.write_bytes(payload)
                        other.replace(target)
                    self.assertTrue(session._preview_last_output())
                    session._requests.put(None)

                session.configure = configure
                session.csv_report_result = preview
                def bounded_requests():
                    try:
                        while (item := session._requests.get(timeout=2)) is not None:
                            yield item
                    except Empty:
                        self.fail("report output did not finish")

                session.requests = bounded_requests
                session.verified_report_output = verified
                shown = session.selected_file_result = Mock(wraps=session.selected_file_result)
                with redirect_stdout(StringIO()), patch("jarvis.__main__.brain_decide") as brain:
                    self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=session), 0)
                brain.assert_not_called()
                if mode == "same_file":
                    shown.assert_called_once()
                    self.assertIn("2 satır, 2 sütun", shown.call_args.args[0])
                    self.assertNotIn(str(parent), shown.call_args.args[0])
                else:
                    shown.assert_called_once_with(None)

    @unittest.skipUnless(sys.platform == "win32", "real Windows selected rename")
    def test_rename_from_picker_preserves_identity_and_refuses_wrong_target(self):
        from itertools import product
        modes = ("renamed", "changed", "edited", "collision", "traversal", "cancel", "extension")
        for mode, extension in product(modes, ("txt", "pdf", "docx", "xlsx")):
            with self.subTest(mode=mode, extension=extension), tempfile.TemporaryDirectory() as directory:
                parent = Path(directory).resolve()
                source, target = parent/f"before.{extension}", parent/f"after.{extension}"
                source.write_bytes(b"PRIVATE_RENAME_FIXTURE")
                original = source.stat()
                if mode == "collision":
                    target.write_bytes(b"keep")
                profile = ProfilePaths(parent/"profile")
                conversation = Memory(profile).create_conversation(datetime.now(timezone.utc))
                session = DesktopSession(Mock())

                def configure(origin, *_):
                    session._text_origin = origin
                    picked = session._select_rename_file(source)
                    self.assertIsNotNone(picked)
                    if mode == "changed":
                        source.rename(parent/"original.txt")
                        source.write_bytes(b"PRIVATE_RENAME_FIXTURE")
                    if mode == "edited":
                        os.utime(source, ns=(original.st_atime_ns, original.st_mtime_ns - 2_000_000_000))
                    name = {"traversal": "../" + target.name, "cancel": "",
                            "extension": "after.exe"}.get(mode, target.name)
                    self.assertEqual(session._submit_selected_rename(picked, name),
                                     mode not in ("traversal", "cancel", "extension"))
                    session._requests.put(None)

                session.configure = configure
                with (redirect_stdout(StringIO()) as stdout,
                      patch("jarvis.__main__.brain_decide") as brain):
                    self.assertEqual(text_session(profile, perf_counter(), hub=None,
                                                  desktop=session, conversation_id=conversation), 0)
                brain.assert_not_called()
                if mode == "renamed":
                    self.assertTrue(os.path.samestat(original, target.stat()))
                    self.assertEqual(target.read_bytes(), b"PRIVATE_RENAME_FIXTURE")
                    self.assertFalse(source.exists())
                else:
                    self.assertEqual(source.read_bytes(), b"PRIVATE_RENAME_FIXTURE")
                    if mode == "collision":
                        self.assertEqual(target.read_bytes(), b"keep")
                    else:
                        self.assertFalse(target.exists())
                self.assertEqual("Dosya yeniden adlandırıldı" in stdout.getvalue(), mode == "renamed")
                self.assertNotIn("PRIVATE_RENAME_FIXTURE", stdout.getvalue())
                for entry in profile.root.rglob("*"):
                    if entry.is_file():
                        self.assertNotIn(str(source).encode(), entry.read_bytes())
                        self.assertNotIn(str(target).encode(), entry.read_bytes())

    def test_relocation_rejects_non_document_types_before_observation(self):
        session = DesktopSession(Mock())
        with patch("jarvis.windows_file_handles.observe_read_candidate") as observe:
            self.assertIsNone(session._select_relocation_file("program.exe"))
        observe.assert_not_called()
        self.assertFalse(session._undo_selected_move())

    def test_verified_move_event_enables_undo_without_a_new_view_snapshot(self):
        from jarvis.conversation_view import Activity, ConversationView, Snapshot

        view = Mock()
        view.binding.snapshot = Snapshot("test", "session", 4, ())
        ConversationView.offer_move_undo(view, True)
        view.undo_move.state.assert_called_once_with(["!disabled"])
        view.undo_move.state.reset_mock()
        view.binding.snapshot = Snapshot("test", "session", 5, (),
                                         activities=frozenset((Activity.WORKING,)))
        ConversationView.offer_move_undo(view, True)
        view.undo_move.state.assert_called_once_with(["disabled"])

    @unittest.skipUnless(sys.platform == "win32", "Windows native local move")
    def test_relocate_only_selected_documents_and_undo_only_verified_effect(self):
        from itertools import product
        for quarantine, extension in product((False, True), ("txt", "pdf", "docx", "xlsx")):
            for mode in ("restore", "new_target", "old_target", "edited", "cancel"):
                with self.subTest(mode=mode, quarantine=quarantine, extension=extension), tempfile.TemporaryDirectory() as directory:
                    parent = Path(directory).resolve()
                    destination = parent / "destination"
                    destination.mkdir()
                    name = f"test.{extension}"
                    source, target = parent / name, destination / name
                    source.write_bytes(b"PRIVATE_MOVE_FIXTURE")
                    original = source.stat()
                    profile = ProfilePaths(parent / "profile")
                    session = DesktopSession(Mock())
                    conversation = Memory(profile).create_conversation(datetime.now(timezone.utc))
                    self.assertFalse(session._undo_selected_move())

                    def configure(origin, *_):
                        session._text_origin = origin
                        submit = session._submit_selected_quarantine if quarantine else session._submit_selected_move
                        picked = session._select_relocation_file(source)
                        self.assertIsNotNone(picked)
                        folder = session._select_move_destination(picked, destination)
                        self.assertIsNotNone(folder)
                        if mode == "new_target":
                            target.write_bytes(b"keep destination")
                        if mode == "cancel":
                            self.assertFalse(submit(picked, None))
                            self.assertFalse(submit(picked, folder))
                            session._requests.put(None)
                        else:
                            self.assertTrue(submit(picked, folder))

                    def move_result(proof):
                        session._consume("verified_move", proof)
                        if mode == "new_target":
                            self.assertIsNone(proof)
                            self.assertFalse(session._undo_selected_move())
                        else:
                            self.assertIsNotNone(proof)
                            self.assertEqual(proof.change.kind.value, "quarantine" if quarantine else "move")
                            self.assertFalse(source.exists())
                            self.assertTrue(os.path.samestat(original, target.stat()))
                            if mode == "old_target":
                                source.write_bytes(b"keep original path")
                            if mode == "edited":
                                target.write_bytes(b"edited")
                            session._busy = False
                            self.assertTrue(session._undo_selected_move())
                            self.assertFalse(session._undo_selected_move())
                        session._requests.put(None)

                    session.configure = configure
                    session.file_move_result = move_result
                    with redirect_stdout(StringIO()) as stdout, patch("jarvis.__main__.brain_decide") as brain:
                        self.assertEqual(text_session(profile, perf_counter(), hub=None,
                                                      desktop=session, conversation_id=conversation), 0)
                    brain.assert_not_called()
                    restored = "Ayırma geri alındı" if quarantine else "Taşıma geri alındı"
                    self.assertEqual(restored in stdout.getvalue(), mode == "restore")
                    if mode in ("restore", "new_target", "cancel"):
                        self.assertEqual(source.read_bytes(), b"PRIVATE_MOVE_FIXTURE")
                        self.assertTrue(os.path.samestat(original, source.stat()))
                    if mode == "old_target":
                        self.assertEqual(source.read_bytes(), b"keep original path")
                        self.assertEqual(target.read_bytes(), b"PRIVATE_MOVE_FIXTURE")
                    if mode == "new_target":
                        self.assertEqual(target.read_bytes(), b"keep destination")
                    if mode == "edited":
                        self.assertFalse(source.exists())
                        self.assertEqual(target.read_bytes(), b"edited")
                    if mode in ("restore", "cancel"):
                        self.assertFalse(target.exists())
                    for entry in profile.root.rglob("*"):
                        if entry.is_file():
                            data = entry.read_bytes()
                            self.assertNotIn(b"PRIVATE_MOVE_FIXTURE", data)
                            self.assertNotIn(str(source).encode(), data)
                            self.assertNotIn(str(target).encode(), data)

    def test_core_rejects_foreign_profile_and_unobserved_reference(self):
        request_id = uuid4().hex
        origin = RequestOrigin(uuid4().hex, "local", "owner-profile", RequestSource.UI)
        request = origin.create(request_id, datetime.now(timezone.utc), ui=UIInput(READ_SELECTED_TEXT))
        selected = ContextReference("selected_file", request_id)
        proposal = ActionProposal(READ_SELECTED_TEXT, (Argument("selection", selected),))
        instruction = Instruction(request, proposal)

        def decide(profile, references):
            scoped = TrustedScope(profile, origin.session_id, request_id=request_id,
                                  available_references=references)
            return authorize(instruction, WindowsWorker.typed_catalog, scoped)

        self.assertIsInstance(decide(origin.profile_id, (selected,)), Authorization)
        self.assertEqual(decide("another-profile", (selected,)).reason, Refusal.SCOPE_MISMATCH)
        self.assertEqual(decide(origin.profile_id, ()).reason, Refusal.INVALID_REFERENCE)
        self.assertEqual(decide(origin.profile_id, (ContextReference("selected_file", uuid4().hex),)).reason,
                         Refusal.INVALID_REFERENCE)
        self.assertNotIn(READ_SELECTED_TEXT, {spec.capability_id for spec in WindowsWorker.desktop_brain_catalog.hub.capabilities})

    def test_selected_folder_inventory_is_local_bounded_and_not_recursive(self):
        for mode in ("valid", "stale", "too_many", "cancel"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                parent = Path(directory).resolve()
                chosen = parent / "chosen"
                chosen.mkdir()
                (chosen / "zeta.txt").write_text("PRIVATE_FILE_CONTENT", encoding="utf-8")
                (chosen / "\u0130lk.txt").write_text("test", encoding="utf-8")
                sub = chosen / "subfolder"
                sub.mkdir()
                (sub / "NOT_IN_INVENTORY.txt").touch()
                outside = parent / "outside.txt"
                outside.touch()
                if mode == "too_many":
                    for i in range(128):
                        (chosen / f"entry-{i:03}.txt").touch()
                profile = ProfilePaths(parent / "profile")
                conversation = Memory(profile).create_conversation(datetime.now(timezone.utc))
                session = DesktopSession(Mock())
                session.selected_folder_result = Mock(wraps=session.selected_folder_result)

                def configure(origin, *_):
                    session._text_origin = origin
                    self.assertEqual(session._submit_selected_folder("" if mode == "cancel" else str(chosen)),
                                     mode != "cancel")
                    if mode == "stale":
                        chosen.rename(parent / "original")
                        chosen.mkdir()
                        (chosen / "WRONG_FOLDER.txt").touch()
                    session._requests.put(None)

                session.configure = configure
                with (redirect_stdout(StringIO()) as stdout, patch("jarvis.__main__.brain_decide") as brain):
                    self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=session,
                                                  conversation_id=conversation), 0)
                brain.assert_not_called()
                if mode == "valid":
                    preview = session.selected_folder_result.call_args.args[0]
                    self.assertIn("zeta.txt", preview)
                    self.assertIn("\u0130lk.txt", preview)
                    for forbidden in ("NOT_IN_INVENTORY", "outside.txt", "PRIVATE_FILE_CONTENT", str(chosen)):
                        self.assertNotIn(forbidden, preview)
                elif mode == "cancel":
                    session.selected_folder_result.assert_not_called()
                else:
                    session.selected_folder_result.assert_called_once_with(None)
                self.assertNotIn("zeta.txt", stdout.getvalue())
                for entry in profile.root.rglob("*"):
                    if entry.is_file():
                        self.assertNotIn(b"zeta.txt", entry.read_bytes())

    def test_folder_search_filters_file_type_and_local_modified_dates(self):
        from unittest.mock import call
        from jarvis import file_changes

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            folder = root / "chosen"
            folder.mkdir()
            for name, month, day, hour in (
                ("first.txt", 12, 1, 0), ("last.txt", 12, 20, 23),
                ("too_early.txt", 11, 30, 23), ("too_late.txt", 12, 21, 0),
                ("wrong.csv", 12, 20, 8),
            ):
                path = folder / name
                path.write_text("Genel bilgi\nSu yal\u0131t\u0131m\u0131 15 cm", encoding="utf-8")
                stamp = datetime(2026, month, day, hour).timestamp()
                os.utime(path, (stamp, stamp))

            session = DesktopSession(Mock())
            result = session.folder_search_result = Mock(wraps=session.folder_search_result)

            def configure(origin, *_):
                session._text_origin = origin
                for bad in ({"suffix": ".pdf"}, {"modified_from": "2026-02-30"},
                            {"modified_from": "2026-12-21", "modified_to": "2026-12-20"}):
                    self.assertFalse(session._submit_folder_search(str(folder), "Genel", **bad))
                self.assertTrue(session._submit_folder_search(
                    str(folder), "SU YALITIMI", suffix=".txt", modified_from="2026-12-01",
                    modified_to="2026-12-20"))
                session._requests.put(None)

            session.configure = configure
            with (redirect_stdout(StringIO()), patch("jarvis.__main__.brain_decide") as brain,
                  patch.object(file_changes, "_read_listed_document",
                               wraps=file_changes._read_listed_document) as read):
                self.assertEqual(text_session(ProfilePaths(root / "profile"), perf_counter(),
                                              hub=None, desktop=session), 0)
            brain.assert_not_called()
            body = result.call_args.args[0]
            entries = result.call_args.kwargs["entries"]
            self.assertEqual([entry.file.path.name for entry in entries], ["first.txt", "last.txt"])
            self.assertEqual(read.call_args_list, [
                call(file_changes.ListedFile(entry.folder, entry.file),
                     byte_budget=file_changes.FOLDER_SEARCH_MAX_FILE_BYTES)
                for entry in entries
            ])
            self.assertIn("first.txt (sat\u0131r 2)", body)
            self.assertIn("last.txt (sat\u0131r 2)", body)
            self.assertIn("3 filtre d\u0131\u015f\u0131", body)
            self.assertNotIn("Tarama eksik", body)

    def test_content_search_uses_selected_folder_and_does_not_persist(self):
        from jarvis.windows_worker import SEARCH_FOLDER_CONTENT
        self.assertNotIn(SEARCH_FOLDER_CONTENT,
                         {cap.capability_id for cap in WindowsWorker.desktop_brain_catalog.hub.capabilities})
        for mode in ("valid", "stale", "cancel", "blank"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                folder = root / "chosen"
                folder.mkdir()
                (folder / "evidence.txt").write_text("General terms.\n" * 1600 + "PRIVATE_15_SNIPPET",
                                                       encoding="utf-8")
                (folder / "unreadable.pdf").write_bytes(b"%PDF")
                profile = ProfilePaths(root / "profile")
                session = DesktopSession(Mock())
                result = session.folder_search_result = Mock(wraps=session.folder_search_result)

                def configure(origin, *_):
                    session._text_origin = origin
                    path = "" if mode == "cancel" else str(folder)
                    query = " " if mode == "blank" else "PRIVATE_15"
                    self.assertEqual(session._submit_folder_search(path, query), mode in ("valid", "stale"))
                    if mode == "stale":
                        folder.rename(root / "previous")
                        folder.mkdir()
                        (folder / "wrong.txt").write_text(query, encoding="utf-8")
                    session._requests.put(None)

                session.configure = configure
                with (redirect_stdout(StringIO()) as stdout, patch("jarvis.__main__.brain_decide") as brain):
                    self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=session), 0)
                brain.assert_not_called()
                if mode == "valid":
                    body = result.call_args.args[0]
                    self.assertIn("evidence.txt (sat\u0131r 1601)", body)
                    self.assertEqual([row.file.path.name for row in result.call_args.kwargs["entries"]],
                                     ["evidence.txt"])
                    self.assertIn("Tarama eksik", body)
                    self.assertNotIn("PRIVATE_15", body)
                    self.assertNotIn(str(folder), body)
                elif mode == "stale":
                    result.assert_called_once_with(None, entries=())
                else:
                    result.assert_not_called()
                self.assertNotIn("evidence.txt", stdout.getvalue())
                for entry in profile.root.rglob("*"):
                    if entry.is_file():
                        self.assertNotIn(b"PRIVATE_15", entry.read_bytes())
                        self.assertNotIn(b"evidence.txt", entry.read_bytes())

    def test_search_row_previews_only_the_current_verified_match(self):
        for mode in ("valid", "replaced", "new_search", "large", "large_replaced"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                folder = root / "chosen"
                folder.mkdir()
                match = folder / "match.txt"
                content = b"DO NOT SHOW\nORIGINAL_MATCH\nAlso do not show"
                large = mode in ("large", "large_replaced")
                match.write_bytes(b"unrelated\n" * 4000 + b"7.3 ORIGINAL_MATCH\n  continues here\nDO NOT SHOW"
                                  if large else content)
                (folder / "other.txt").write_bytes(b"UNRELATED")
                session = DesktopSession(Mock())
                preview = session.selected_file_result = Mock(wraps=session.selected_file_result)
                prior_ticket = None

                def search_result(text, *, entries=()):
                    nonlocal prior_ticket
                    if prior_ticket is None:
                        self.assertEqual([entry.file.path.name for entry in entries], ["match.txt"])
                    session._consume("folder_search_result", (text, entries))
                    ticket = session._folder_ticket
                    if prior_ticket is not None:
                        self.assertEqual(entries, ())
                        self.assertFalse(session._submit_inventory_row(prior_ticket, 0))
                    else:
                        if mode == "new_search":
                            prior_ticket = ticket
                            self.assertIsNotNone(ticket)
                            self.assertTrue(session._submit_folder_search(str(folder), "nonexistent"))
                            self.assertIsNone(session._folder_ticket)
                            return
                        if mode in ("replaced", "large_replaced"):
                            replacement = root / "other-version.txt"
                            replacement.write_bytes(b"REPLACED_MATCH")
                            replacement.replace(match)
                        self.assertTrue(session._submit_inventory_row(ticket, 0))
                    session._requests.put(None)

                def configure(origin, *_):
                    session._text_origin = origin
                    self.assertTrue(session._submit_folder_search(str(folder), "original_match continues" if large else "original_match"))

                session.configure = configure
                session.folder_search_result = search_result
                with (redirect_stdout(StringIO()) as stdout, patch("jarvis.__main__.brain_decide") as brain):
                    self.assertEqual(text_session(ProfilePaths(root / "profile"), perf_counter(),
                                                  hub=None, desktop=session), 0)
                brain.assert_not_called()
                self.assertNotIn("ORIGINAL_MATCH", stdout.getvalue())
                if mode == "large":
                    preview.assert_called_once()
                    text = preview.call_args.args[0]
                    self.assertIn("4001", text)
                    self.assertIn("4002", text)
                    self.assertIn("7.3 ORIGINAL_MATCH\n  continues here", text)
                    self.assertNotIn("DO NOT SHOW", text)
                    self.assertNotIn("unrelated", text)
                elif mode in ("valid", "replaced", "large_replaced"):
                    preview.assert_called_once_with(
                        "match.txt (sat\u0131r 2)\nORIGINAL_MATCH" if mode == "valid" else None)
                else:
                    preview.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "Windows folder notification")
    def test_one_selected_folder_watch_delivers_one_local_result(self):
        from hashlib import sha256
        from jarvis.documents.file_events import snapshot

        for mode in ("changed", "cancel", "stale"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                parent = Path(directory).resolve()
                folder = parent / "chosen"
                folder.mkdir()
                payload = b"SYNTHETIC_WATCH_CONTENT"
                file = folder / "watch-result.txt"
                profile = ProfilePaths(parent / "profile")
                session = DesktopSession(Mock())
                result = session.folder_watch_result = Mock(wraps=session.folder_watch_result)
                captures = []

                def configure(origin, *_):
                    session._text_origin = origin
                    self.assertEqual(session._submit_folder_watch("" if mode == "cancel" else str(folder)),
                                     mode != "cancel")
                    if mode == "stale":
                        folder.rename(parent / "original")
                        folder.mkdir()
                        file.write_bytes(b"other folder")
                    session._requests.put(None)

                def capture(selected):
                    observed = snapshot(selected)
                    captures.append(observed)
                    if len(captures) == 1:
                        file.write_bytes(payload)
                    return observed

                session.configure = configure
                with (redirect_stdout(StringIO()) as stdout, patch("jarvis.__main__.brain_decide") as brain,
                      patch("jarvis.documents.file_events.snapshot", side_effect=capture)):
                    self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=session), 0)
                brain.assert_not_called()
                self.assertNotIn("watch-result.txt", stdout.getvalue())
                if mode == "changed":
                    result.assert_called_once()
                    self.assertEqual(len(captures), 2)
                    report = result.call_args.args[0]
                    self.assertIn(file.name, report)
                    self.assertIn(str(file.stat().st_ino), report)
                    self.assertIn(f"{len(payload)} bayt", report)
                    self.assertIn(sha256(payload).hexdigest(), report)
                    self.assertEqual(report.count(file.name), 1)
                    self.assertNotIn(str(parent), report)
                    session._consume("folder_watch_result", report)
                    cards = [m for m in session._messages if "watch-result.txt" in m.text]
                    self.assertEqual(len(cards), 1)
                else:
                    self.assertEqual(captures, [])
                    if mode == "cancel":
                        result.assert_not_called()
                    else:
                        result.assert_called_once_with(None)
                for entry in profile.root.rglob("*"):
                    if entry.is_file():
                        data = entry.read_bytes()
                        self.assertNotIn(payload, data)
                        self.assertNotIn(b"watch-result.txt", data)

    def test_inventory_row_reads_only_the_observed_version_and_current_list(self):
        for mode in ("valid", "replaced", "edited", "moved_folder", "old_list", "bad_row", "unsupported"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                folder = root / "chosen"
                folder.mkdir()
                file = folder / ("entry.pdf" if mode == "unsupported" else "entry.txt")
                file.write_bytes(b"ORIGINAL_LISTED")
                profile = ProfilePaths(root / "profile")
                session = DesktopSession(Mock())
                result = session.selected_file_result = Mock(wraps=session.selected_file_result)
                received = []

                def folder_result(value, *, entries=()):
                    session._consume("selected_folder_result", (value, entries))
                    received.append(value)
                    ticket = session._folder_ticket
                    if mode == "old_list" and len(received) == 1:
                        received.append(ticket)
                        self.assertTrue(session._submit_selected_folder(str(folder)))
                        return
                    if mode == "old_list":
                        self.assertFalse(session._submit_inventory_row(received[1], 0))
                    elif mode == "unsupported":
                        self.assertEqual(len(entries), 1)
                        self.assertFalse(session._submit_inventory_row(ticket, 0))
                    elif mode == "bad_row":
                        self.assertFalse(session._submit_inventory_row(ticket, -1))
                        self.assertFalse(session._submit_inventory_row(ticket, 3))
                    else:
                        if mode == "replaced":
                            new_file = folder / "replacement.txt"
                            new_file.write_bytes(b"FOREIGN_REPLACED")
                            new_file.replace(file)
                        elif mode == "edited":
                            file.write_bytes(b"EDITED_CONTENT!")
                        elif mode == "moved_folder":
                            old = root / "old-folder"
                            folder.rename(old)
                            folder.mkdir()
                            (old / file.name).rename(file)
                        self.assertTrue(session._submit_inventory_row(ticket, 0))
                    session._requests.put(None)

                session.selected_folder_result = folder_result

                def configure(origin, *_):
                    session._text_origin = origin
                    self.assertTrue(session._submit_selected_folder(str(folder)))

                session.configure = configure
                with (redirect_stdout(StringIO()) as stdout, patch("jarvis.__main__.brain_decide") as brain):
                    self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=session), 0)
                brain.assert_not_called()
                if mode in ("old_list", "bad_row", "unsupported"):
                    result.assert_not_called()
                else:
                    result.assert_called_once_with("ORIGINAL_LISTED" if mode == "valid" else None)
                self.assertNotIn("ORIGINAL_LISTED", stdout.getvalue())
                self.assertNotIn(str(folder), stdout.getvalue())

    @unittest.skipUnless(__import__("sys").platform == "win32", "native Windows saved output")
    def test_last_output_revalidates_saved_identity_and_bytes_without_resaving(self):
        from jarvis.windows_device import WindowsDevice

        marker = "SYNTHETIC_SAVED_18409"
        for mode in ("valid", "edited", "same_bytes_replacement", "none"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                base = Path(directory).resolve()
                path = base / "output.txt"
                profile = ProfilePaths(base / "profile")
                session = DesktopSession(Mock())
                result = session.selected_file_result = Mock(wraps=session.selected_file_result)

                def configure(origin, *_):
                    session._text_origin = origin
                    self.assertFalse(session._preview_last_output())
                    if mode == "none":
                        session._requests.put(None)
                    else:
                        self.assertTrue(session._save_new_text(str(path), marker))

                def saved(path_value, text, identity, **kwargs):
                    session._consume("saved_text", ((path_value, text, identity), False, None))
                    session._busy = False  # allow the next click after the verified save reply
                    if mode == "edited":
                        path.write_bytes(b"!" * len(marker))
                    elif mode == "same_bytes_replacement":
                        replacement = base / "replacement.txt"
                        replacement.write_bytes(marker.encode())
                        replacement.replace(path)
                    self.assertTrue(session._preview_last_output())
                    session._requests.put(None)

                session.configure = configure
                session.saved_text = saved
                with (redirect_stdout(StringIO()) as stdout, patch("jarvis.__main__.brain_decide") as brain,
                      patch.object(WindowsDevice, "open_saved_notepad") as open_editor):
                    self.assertEqual(text_session(profile, perf_counter(), hub=None, desktop=session), 0)
                open_editor.assert_not_called()
                brain.assert_not_called()
                if mode == "none":
                    self.assertFalse(path.exists())
                    result.assert_not_called()
                else:
                    result.assert_called_once_with(marker if mode == "valid" else None)
                    self.assertEqual(path.read_bytes(), b"!" * len(marker) if mode == "edited" else marker.encode())
                self.assertNotIn(marker, stdout.getvalue())

    def test_late_transfer_cannot_replace_the_latest_verified_output(self):
        session = DesktopSession(Mock())
        old_ticket = session.track_document_transfer()
        current_ticket = session.track_document_transfer()
        old = Mock()
        session._consume("verified_output", (old, old_ticket))
        self.assertIsNone(session._last_saved_output)
        verified = Mock()
        session._consume("verified_output", (verified, current_ticket))
        self.assertIs(session._last_saved_output, verified)
        session._consume("saved_text", (("fresh.txt", "fresh", "a" * 64), False, None))
        session._consume("verified_output", (old, current_ticket))
        self.assertEqual(session._last_saved_output.text, "fresh")

    def test_rejected_replacement_discards_pending_attachment_but_cancel_does_not(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory).resolve()
            original = folder / "original.txt"
            original.write_text("first selection", encoding="utf-8")
            rejected = folder / "replacement.pdf"
            rejected.write_text("unsupported fixture", encoding="utf-8")
            session = DesktopSession(Mock())
            session.view = Mock()
            session._text_origin = RequestOrigin(uuid4().hex, "local", "owner-profile", RequestSource.TEXT)

            self.assertTrue(session._attach_text_file(str(original)))
            first = session._pending_file_attachment
            self.assertFalse(session._attach_text_file(""))
            self.assertIs(session._pending_file_attachment, first)
            self.assertFalse(session._attach_text_file(str(rejected)))
            session.view.offer_text_attachment.assert_called_with(False)
            self.assertIsNone(session._pending_file_attachment)

            self.assertTrue(session._submit("Eklediğim dosyayı göster."))
            request = session._requests.get_nowait()
            self.assertEqual(request.source, RequestSource.TEXT)
            self.assertEqual(request.text, "Eklediğim dosyayı göster.")

    def test_written_attachment_provides_only_an_opaque_current_reference(self):
        import json
        from jarvis.providers.provider import ModelAccess, ModelClass, ModelReply, ModelRoute, ProviderBinding, ProviderHub

        for mode in ("valid", "chat", "unreferenced", "wrong_ref", "changed", "replaced_during_model"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                base = Path(directory).resolve()
                target = base / "PRIVATE_NAME_712.txt"
                contents = "PRIVATE_BYTES_3409"
                target.write_text(contents, encoding="utf-8")
                profile = ProfilePaths(base / "profile")
                session = DesktopSession(Mock())
                result = session.selected_file_result = Mock(wraps=session.selected_file_result)
                captures = []
                route = ModelRoute("fixture", "fixture-model", ModelAccess.LOCAL)

                self_test = self

                class Provider:
                    async def generate(self, route, call, *, credential):
                        captures.append("\n".join(part.text for part in call.messages))
                        request = call.request
                        if mode == "replaced_during_model":
                            original = target.with_name("fixture-original.txt")
                            target.rename(original)
                            target.write_bytes(original.read_bytes())
                            self_test.assertNotEqual(target.stat().st_ino, original.stat().st_ino)
                        ref = dict(kind="selected_file",
                                   reference_id=uuid4().hex if mode == "wrong_ref" else request.request_id)
                        if mode == "chat":
                            payload = dict(kind="chat", intent="decline", relation=None, task_shape=None,
                                           domain_id=None, expert_id=None, references=[], missing_fields=[],
                                           memory_question=False, reply="No action", action=None)
                        else:
                            payload = dict(kind="task", intent="local preview", relation="new", task_shape="direct",
                                           domain_id="documents", expert_id="documents", memory_question=False,
                                           references=[] if mode == "unreferenced" else [ref], missing_fields=[],
                                           reply="Preview", action=dict(capability_id=READ_SELECTED_TEXT,
                                                                        arguments=[dict(name="selection", value=ref)]))
                        return ModelReply(route.model_id, json.dumps(dict(schema_version=1, kind="brain_decision",
                                                                           payload=payload)))

                def configure(origin, *_):
                    session._text_origin = origin
                    self.assertTrue(session._attach_text_file(str(target)))
                    self.assertTrue(session._submit("Ekledi\u011fim metni burada g\u00f6ster."))
                    self.assertIsNone(session._pending_file_attachment)
                    if mode == "changed":
                        target.write_text("CHANGED", encoding="utf-8")
                    session._requests.put(None)

                session.configure = configure
                hub = ProviderHub((ProviderBinding(route, Provider(), (ModelClass.BRAIN,)),))
                with redirect_stdout(StringIO()) as stdout:
                    self.assertEqual(text_session(profile, perf_counter(), hub=hub, desktop=session, route=route), 0)
                self.assertTrue(captures)
                self.assertIn("selected_file", captures[0])
                for leaked in (contents, "PRIVATE_NAME_712", str(target)):
                    self.assertNotIn(leaked, "\n".join(captures) + stdout.getvalue())
                    for local in profile.root.rglob("*"):
                        if local.is_file():
                            self.assertNotIn(leaked.encode(), local.read_bytes())
                if mode in ("valid", "changed", "replaced_during_model"):
                    result.assert_called_once_with(contents if mode == "valid" else None)
                else:
                    result.assert_not_called()


    def test_pdf_search_phrase_draft_only_sends_explicit_user_query(self):
        from asyncio import run
        from jarvis.document_discovery import draft_document_search_phrases
        from jarvis.providers.provider import ModelAccess, ModelClass, ModelReply, ModelRoute, ProviderBinding, ProviderHub

        with tempfile.TemporaryDirectory() as directory:
            profile = ProfilePaths(Path(directory).resolve() / "test")
            origin = RequestOrigin(uuid4().hex, "local", profile.root.name, RequestSource.UI)
            request = origin.create(uuid4().hex, datetime.now(timezone.utc),
                                    ui=UIInput("document.text_query_draft"))
            wrong_intent = origin.create(uuid4().hex, datetime.now(timezone.utc),
                                         ui=UIInput("document.workbook_filter_draft"))
            query = "Kaplamadan su sizmasini engelleyen madde nerede?"
            calls = []
            replies = iter(('{"phrases":["su yalitimi","waterproof membrane",""]}',
                            '{"phrases":["su yalitimi","waterproof membrane"]}',
                            '{"phrases":["su yalitimi","SU YALITIMI"]}',
                            '{"phrases":["waterproofing membrane overlap","minimum membrane lap"]}'))

            class Adapter:
                async def generate(self, route, call, *, credential):
                    calls.append(call)
                    return ModelReply(route.model_id, next(replies))

            gemini = ModelRoute("gemini", "gemini-3.5-flash-lite", ModelAccess.FREE_REMOTE)
            local = ModelRoute("llama.cpp", "local-fixture", ModelAccess.LOCAL)
            hub = ProviderHub((ProviderBinding(gemini, Adapter(), (ModelClass.BRAIN,)),))
            with patch("jarvis.providers.provider.ProfileSecrets.read", return_value="fixture-key"):
                self.assertIsNone(run(draft_document_search_phrases(hub, profile, local, request, query)))
                self.assertIsNone(run(draft_document_search_phrases(hub, profile, gemini, wrong_intent, query)))
                self.assertIsNone(run(draft_document_search_phrases(hub, profile, gemini, request, "token: test-secret123")))
                self.assertEqual(calls, [])
                self.assertIsNone(run(draft_document_search_phrases(hub, profile, gemini, request, query)))
                self.assertEqual(run(draft_document_search_phrases(hub, profile, gemini, request, query)),
                                 ("su yalitimi", "waterproof membrane"))
                self.assertIsNone(run(draft_document_search_phrases(hub, profile, gemini, request, query)))
                self.assertEqual(run(draft_document_search_phrases(
                    hub, profile, gemini, request, query, english_passages=True)),
                    ("waterproofing membrane overlap", "minimum membrane lap"))
            self.assertEqual([c.messages[1].text for c in calls], [query] * 4)
            self.assertIn("English construction", calls[-1].messages[0].text)
            self.assertTrue(all(len(c.messages) == 2 and c.request.text is None for c in calls))
