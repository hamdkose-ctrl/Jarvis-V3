"""15 preparation: real temporary files, not a production acceptance test."""
from hashlib import sha256
from pathlib import Path
import tempfile
import sys
import unittest

from jarvis.file_documents import (ReadFailure, inventory)
from jarvis.file_identity import FileObservationError, select_file
from jarvis.documents.structured_documents import read_document, read_documents


class FileDocumentTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def make(self, name, data):
        path = self.root / name
        path.write_bytes(data)
        return path

    def test_local_folder_content_search_reports_first_line_and_partial_coverage(self):
        from jarvis.file_changes import select_folder_search, read_folder_search
        self.make("hit.txt", "başlık\nIŞIK Gizli-alıntı\nışık yeniden".encode())
        self.make("plain.md", b"no match")
        self.make("broken.csv", b"\xff")
        self.make("unsupported.xlsx", b"not read")
        child = self.root / "child"
        child.mkdir()
        (child / "nested.txt").write_text("ışık", encoding="utf-8")
        result = read_folder_search(select_folder_search(self.root, "ışık"))
        self.assertIn("hit.txt (satır 2)", result)
        self.assertIn("1 eşleşen dosya, 2 okunan dosya, 3 atlanan öğe", result)
        self.assertNotIn("Gizli-alıntı", result)
        self.assertNotIn("nested.txt", result)
        self.assertNotIn("plain.md", result)

    def test_document_index_version_one_is_rebuilt_with_exact_page_coverage(self):
        import sqlite3
        from contextlib import closing
        from jarvis.document_index import DocumentFolderIndex
        from jarvis.file_changes import select_folder_preview

        folder = self.root / "docs"
        folder.mkdir()
        index = self.root / "document-index.sqlite3"
        with closing(sqlite3.connect(index)) as db:
            db.execute("CREATE TABLE scope(path TEXT, device TEXT, inode TEXT, reader TEXT)")
            db.execute("CREATE TABLE files(id INTEGER PRIMARY KEY, name TEXT UNIQUE, digest TEXT)")
            db.execute("CREATE VIRTUAL TABLE lex USING fts5(body, content='', contentless_delete=1, tokenize='trigram case_sensitive 1')")
            db.execute("INSERT INTO files VALUES(1,'old.docx','old')")
            db.execute("INSERT INTO lex(rowid,body) VALUES(1,'legacy')")
            db.execute("PRAGMA user_version=1")
            db.commit()
        scope = select_folder_preview(folder)
        with DocumentFolderIndex(index, scope, ".pdf") as view:
            self.assertIsNone(view.current("old.docx", "old"))
            view.remember("200.pdf", "sha", ("pressure",), coverage=200)
        with DocumentFolderIndex(index, scope, ".pdf") as view:
            self.assertEqual(view.misses("200.pdf", "sha", ("paint",)), 200)
            self.assertIsNone(view.misses("200.pdf", "sha", ("pressure",)))
            self.assertIsNone(view.misses("200.pdf", "changed", ("paint",)))

    def test_document_index_purges_deleted_terms_without_losing_other_files(self):
        import sqlite3
        from contextlib import closing
        from jarvis.document_index import DocumentFolderIndex
        from jarvis.file_changes import select_folder_preview

        index = self.root / "document-index.sqlite3"
        with DocumentFolderIndex(index, select_folder_preview(self.root), ".pdf") as view:
            view.remember("old.pdf", "old", ("xqz",))
            view.remember("keep.pdf", "keep", ("abc",))
        self.assertIn(b"xqz", index.read_bytes())
        with DocumentFolderIndex(index, select_folder_preview(self.root), ".pdf") as view:
            self.assertEqual(view.misses("keep.pdf", "keep", ("out",)), 1)
            view.forget("old.pdf")
        self.assertFalse(b"xqz" in index.read_bytes(), "deleted trigram remained in the database")
        self.assertFalse(index.with_name(index.name + "-journal").exists())
        with closing(sqlite3.connect(index)) as db:
            self.assertEqual(db.execute("SELECT body FROM lex").fetchall(), [(None,)])
        with DocumentFolderIndex(index, select_folder_preview(self.root), ".pdf") as view:
            self.assertIsNotNone(view.current("keep.pdf", "keep"))
            self.assertIsNone(view.current("old.pdf", "old"))
            view.clear()
        self.assertFalse(b"abc" in index.read_bytes(), "cleared trigram remained in the database")

    def test_document_index_rebuilds_version_two_without_legacy_terms(self):
        import sqlite3
        from contextlib import closing
        from jarvis.document_index import DocumentFolderIndex
        from jarvis.file_changes import select_folder_preview

        index = self.root / "document-index.sqlite3"
        scope = select_folder_preview(self.root)
        with DocumentFolderIndex(index, scope, ".pdf") as view:
            view.remember("old.pdf", "old", ("xqz",))
        with closing(sqlite3.connect(index)) as db:
            db.execute("PRAGMA user_version=2")
        self.assertIn(b"xqz", index.read_bytes())
        with DocumentFolderIndex(index, scope, ".pdf") as view:
            self.assertIsNone(view.current("old.pdf", "old"))
            self.assertEqual(view.db.execute("PRAGMA user_version").fetchone()[0], 3)
        self.assertFalse(b"xqz" in index.read_bytes(), "legacy trigram survived migration")

    def test_pdf_index_reuses_only_complete_source_bound_text_and_keeps_page_evidence(self):
        from jarvis.file_changes import read_folder_search, select_folder_search
        from jarvis.file_documents import PdfTextMatches, SourceValue
        from jarvis.file_identity import FileObservationError

        folder = self.root / "pdf"
        folder.mkdir()
        first, second, scan = (folder / name for name in ("a.pdf", "b.pdf", "scan.pdf"))
        first.write_bytes(b"electricity consumption")
        second.write_bytes(b"paint")
        scan.write_bytes(b"scan")
        index = self.root / "document-index.sqlite3"
        indexed, searched = [], []

        def index_read(raw):
            indexed.append(raw)
            if raw == b"scan":
                raise FileObservationError("pdf_index_incomplete")
            return ("intro", raw.decode())

        def search(raw, phrase):
            searched.append(raw)
            if raw == b"scan":
                return PdfTextMatches((), 2, 1, False)
            match = (SourceValue("page:2", raw.decode()),) if phrase in raw.decode() else ()
            return PdfTextMatches(match, 2, 0, False)

        def run(query):
            request = select_folder_search(folder, query, suffix=".pdf", pdf_search=search,
                                           pdf_index_read=index_read, index_mode="use")
            request.index_path = index
            return read_folder_search(request), request.entries

        output, rows = run("electricity consumption")
        self.assertEqual([r.file.path for r in rows], [first])
        self.assertEqual(rows[0].match.page, 2)
        self.assertEqual(set(indexed), {b"electricity consumption", b"paint", b"scan"})
        self.assertEqual(set(searched), {b"electricity consumption", b"scan"})
        self.assertIn("1 okunamayan PDF", output)
        indexed.clear(); searched.clear()
        output, rows = run("paint")
        self.assertEqual([r.file.path for r in rows], [second])
        self.assertEqual(indexed, [])
        self.assertIn("1 okunamayan PDF", output)
        self.assertEqual(set(searched), {b"paint", b"scan"})
        first.write_bytes(b"paint changed")
        indexed.clear(); searched.clear()
        output, rows = run("paint")
        self.assertEqual({r.file.path for r in rows}, {first, second})
        self.assertEqual(indexed, [b"paint changed"])
        scan.write_bytes(b"paint replacement")
        indexed.clear(); searched.clear()
        output, rows = run("paint")
        self.assertEqual({r.file.path for r in rows}, {first, second, scan})
        self.assertEqual(indexed, [b"paint replacement"])

    def test_pdf_index_does_not_cache_a_transient_error_as_partial(self):
        from jarvis.file_changes import read_folder_search, select_folder_search
        from jarvis.file_documents import PdfTextMatches

        folder = self.root / "pdf"
        folder.mkdir()
        (folder / "source.pdf").write_bytes(b"source")
        calls = []

        def index_read(raw):
            calls.append("index")
            if len(calls) == 1:
                raise FileObservationError("transient_reader_failure")
            return ("verified text",)

        def search(raw, phrase):
            calls.append("search")
            return PdfTextMatches((), 1, 0, False)

        for _ in range(3):
            request = select_folder_search(folder, "unrelated", suffix=".pdf", pdf_search=search,
                                           pdf_index_read=index_read, index_mode="use")
            request.index_path = self.root / "document-index.sqlite3"
            read_folder_search(request)
            self.assertEqual(request.entries, ())
        self.assertEqual(calls, ["index", "search", "index"])

    def test_mixed_format_index_reuses_verified_word_and_pdf_candidates(self):
        from jarvis.file_changes import DOCUMENT_SEARCH_FORMATS, read_folder_search, select_folder_search
        from jarvis.file_documents import LocalStructuredPreview, SourceValue, PdfTextMatches

        folder = self.root / "mixed"
        folder.mkdir()
        pdf, word = folder / "a.pdf", folder / "a.docx"
        pdf.write_bytes(b"pressure test")
        word.write_bytes(b"electricity consumption")
        index = self.root / "document-index.sqlite3"
        calls = []

        class Reader(LocalStructuredPreview):
            def supports(self, path):
                return path.suffix == ".docx"

        def decode(suffix, raw):
            calls.append(("word", raw))
            return (SourceValue("body:block:1:paragraph", raw.decode()),)

        def index_read(raw):
            calls.append(("index", raw))
            return ("intro", raw.decode())

        def pdf_search(raw, phrase):
            calls.append(("pdf", raw))
            return PdfTextMatches((SourceValue("page:2", raw.decode()),)
                                  if phrase in raw.decode() else (), 2, 0, False)

        def run(query, mode="use"):
            selection = select_folder_search(folder, query, suffix=DOCUMENT_SEARCH_FORMATS,
                                             word_reader=Reader(decode), pdf_search=pdf_search,
                                             pdf_index_read=index_read, index_mode=mode)
            selection.index_path = index
            result = read_folder_search(selection)
            return result, selection.entries

        _, rows = run("pressure")
        self.assertEqual([r.file.path for r in rows], [pdf])
        self.assertEqual(rows[0].match.page, 2)
        calls.clear()
        _, rows = run("electricity")
        self.assertEqual([r.file.path for r in rows], [word])
        self.assertEqual(calls, [("word", b"electricity consumption")])
        calls.clear()
        _, rows = run("unrelated")
        self.assertEqual(rows, ())
        self.assertEqual(calls, [])
        word.write_bytes(b"pressure changed")
        _, rows = run("pressure")
        self.assertEqual({r.file.path for r in rows}, {pdf, word})
        self.assertEqual(set(calls), {("word", b"pressure changed"), ("pdf", b"pressure test")})
        calls.clear()
        run("pressure", "clear")
        self.assertEqual(set(calls), {("word", b"pressure changed"), ("pdf", b"pressure test")})

    def test_explicit_word_index_reuses_verified_digest_and_refreshes_changed_sources(self):
        from jarvis.file_changes import select_folder_search, read_folder_search
        from jarvis.file_documents import LocalStructuredPreview, SourceValue

        folder = self.root / "docs"
        folder.mkdir()
        old, other = folder / "first.docx", folder / "second.docx"
        old.write_bytes(b"elektrik")
        other.write_bytes(b"pressure")
        index = self.root / "document-index.sqlite3"
        calls = []

        class Reader(LocalStructuredPreview):
            def supports(self, path):
                return path.suffix == ".docx"

        def decode(suffix, raw):
            calls.append(raw)
            return (SourceValue("body:block:1:paragraph", raw.decode()),)

        reader = Reader(decode)

        def search(query, *, mode="use"):
            request = select_folder_search(folder, query, suffix=".docx", word_reader=reader,
                                           index_mode=mode)
            request.index_path = index
            return read_folder_search(request), request.entries

        result, rows = search("elektrik")
        self.assertEqual([r.file.path for r in rows], [old])
        self.assertTrue(index.is_file())
        self.assertEqual(len(calls), 2)
        calls.clear()
        result, rows = search("pressure")
        self.assertEqual([r.file.path for r in rows], [other])
        self.assertEqual(calls, [b"pressure"])
        self.assertIn("1 indeks adayı elendi", result)
        calls.clear()
        old.write_bytes(b"pressure changed")
        result, rows = search("pressure")
        self.assertEqual({r.file.path for r in rows}, {old, other})
        self.assertEqual(set(calls), {b"pressure", b"pressure changed"})
        other.unlink()
        calls.clear()
        result, rows = search("elektrik")
        self.assertEqual(rows, ())
        self.assertEqual(calls, [])
        result, rows = search("pressure", mode="clear")
        self.assertEqual([r.file.path for r in rows], [old])
        self.assertIn("İndeks temizlendi", result)
        from contextlib import closing
        import sqlite3
        with closing(sqlite3.connect(index)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM files").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM lex").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM scope").fetchone()[0], 0)
        calls.clear()
        search("pressure")
        self.assertEqual(calls, [b"pressure changed"])
        calls.clear()
        result, rows = search("pr")
        self.assertEqual([r.file.path for r in rows], [old])
        self.assertEqual(calls, [b"pressure changed"])
        calls.clear()
        # A regular search must not use or alter the cached index.
        original = index.read_bytes()
        normal = select_folder_search(folder, "pressure", suffix=".docx", word_reader=reader)
        read_folder_search(normal)
        self.assertEqual(index.read_bytes(), original)
        self.assertEqual(calls, [b"pressure changed"])

    def test_word_index_scope_is_replaced_and_other_profile_is_independent(self):
        from contextlib import closing
        import sqlite3
        from jarvis.file_changes import select_folder_search, read_folder_search
        from jarvis.file_documents import LocalStructuredPreview, SourceValue

        class Reader(LocalStructuredPreview):
            def supports(self, path):
                return path.suffix == ".docx"

        reader = Reader(lambda suffix, raw: (SourceValue("body:block:1:text", raw.decode()),))
        a, b, pa, pb = (self.root / n for n in ("a", "b", "profile-a", "profile-b"))
        for path in (a, b, pa, pb):
            path.mkdir()
        (a / "same.docx").write_bytes(b"pressure test unique")
        (b / "same.docx").write_bytes(b"paint sample unique")
        def run(folder, profile, term):
            request = select_folder_search(folder, term, suffix=".docx", word_reader=reader,
                                           index_mode="use")
            request.index_path = profile / "document-index.sqlite3"
            read_folder_search(request)
            return request.entries
        self.assertEqual(len(run(a, pa, "pressure")), 1)
        self.assertEqual(len(run(a, pb, "pressure")), 1)
        self.assertEqual(run(b, pa, "pressure"), ())
        for path, count in ((pa, 0), (pb, 1)):
            with closing(sqlite3.connect(path / "document-index.sqlite3")) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM lex WHERE lex MATCH ?", ("pressure",)).fetchone()[0],
                                 count)

    def test_word_folder_search_reports_a_source_paragraph_and_rejects_replacement(self):
        from jarvis.file_changes import read_document_preview, read_folder_search, select_folder_search
        from dataclasses import replace
        from jarvis.file_documents import LocalStructuredPreview, SourceValue

        class WordReader(LocalStructuredPreview):
            def supports(self, path):
                return path.suffix == ".docx"

            def select(self, path):
                selected = super().select(path)
                return replace(selected, reader=replace(self, decode=decode))

        def unbound(suffix, raw):
            raise FileObservationError("unbound_document_target")

        def decode(suffix, raw):
            if raw == b"target":
                return (SourceValue("body:block:1:row:1:column:1", "Kenar payı 99 cm."),
                        SourceValue("body:block:3:paragraph", "Kenar payı 15 cm."))
            return (SourceValue("body:block:1:row:1:column:1", "Kenar payı 99 cm."),)

        hit = self.make("A.docx", b"target")
        self.make("B.docx", b"table-only")
        self.make("C.docx", b"0" * (64 * 1024 + 1))
        self.make("D.txt", b"Kenar payi")
        request = select_folder_search(self.root, "kenar payı 15 cm", suffix=".docx",
                                       word_reader=WordReader(unbound))
        result = read_folder_search(request)
        self.assertIn("A.docx (bölüm 3)", result)
        self.assertNotIn("B.docx", result)
        self.assertIn("1 atlanan öğe", result)
        self.assertIn("önizleme", result)
        self.assertIn("Tarama eksik", result)
        self.assertEqual(len(request.entries), 1)
        self.assertEqual(read_document_preview(request.entries[0]), "A.docx (bölüm 3)\nKenar payı 15 cm.")
        hit.write_bytes(b"change")
        with self.assertRaises(FileObservationError):
            read_document_preview(request.entries[0])

    def test_word_folder_search_finds_only_grounded_candidates_from_reviewed_phrases(self):
        from jarvis.file_changes import read_document_preview, read_folder_search, select_folder_search
        from jarvis.file_documents import LocalStructuredPreview, SourceValue

        class WordReader(LocalStructuredPreview):
            def supports(self, path):
                return path.suffix == ".docx"

        paragraphs = {b"a": "Electrical riser: apply intumescent mastic.", b"b": "Seal bathroom tiles."}
        calls = []
        def decode(suffix, raw):
            calls.append(raw)
            return (SourceValue("body:block:2:paragraph", paragraphs[raw]),)

        self.make("A.docx", b"a")
        self.make("B.docx", b"b")
        reader = WordReader(decode)
        literal = select_folder_search(self.root, "yangın durdurucu", suffix=".docx", word_reader=reader)
        self.assertIn("0 eşleşen dosya", read_folder_search(literal))
        calls.clear()
        candidates = select_folder_search(self.root, "yangın durdurucu", suffix=".docx", word_reader=reader,
                                          alternative_phrases=("intumescent mastic", "firestop sealant"))
        result = read_folder_search(candidates)
        self.assertIn("1 aday dosya", result)
        self.assertIn('Aday: A.docx (bölüm 2) | Eşleşen ifade: "intumescent mastic"', result)
        self.assertNotIn("B.docx", result)
        self.assertCountEqual(calls, (b"a", b"b"))
        self.assertEqual(len(candidates.entries), 1)
        self.assertIn("Electrical riser: apply intumescent mastic.", read_document_preview(candidates.entries[0]))
        self.assertCountEqual(calls, (b"a", b"b"))

    def test_one_folder_search_keeps_separate_pdf_and_word_evidence(self):
        from jarvis.file_changes import read_document_preview, read_folder_search, select_folder_search
        from jarvis.file_documents import DocumentIsolationUnavailable, LocalStructuredPreview, PdfTextMatches, SourceValue

        class WordReader(LocalStructuredPreview):
            def supports(self, path):
                return path.suffix == ".docx"

        self.make("A.pdf", b"a")
        self.make("B.docx", b"b")
        self.make("C.txt", b"firestop sealant")
        calls = []
        def pdf_search(raw, phrases):
            calls.append(raw)
            return 1, PdfTextMatches((SourceValue("page:2", "Use firestop sealant at the riser."),), 2, 0, False)
        def decode(suffix, raw):
            calls.append(raw)
            return (SourceValue("body:block:3:paragraph", "Apply intumescent mastic."),)

        options = dict(suffix=(".pdf", ".docx"), alternative_phrases=("firestop sealant", "intumescent mastic"),
                       pdf_search=pdf_search, word_reader=WordReader(decode))
        request = select_folder_search(self.root, "yangın durdurucu", **options)
        result = read_folder_search(request)
        self.assertIn("2 aday dosya", result)
        self.assertIn("A.pdf (sayfa 2)", result)
        self.assertIn("B.docx (bölüm 3)", result)
        self.assertNotIn("C.txt", result)
        self.assertCountEqual(calls, (b"a", b"b"))
        self.assertCountEqual((read_document_preview(entry) for entry in request.entries),
                              ("A.pdf (sayfa 2)\nUse firestop sealant at the riser.",
                               "B.docx (bölüm 3)\nApply intumescent mastic."))
        with self.assertRaises(DocumentIsolationUnavailable):
            select_folder_search(self.root, "yangın durdurucu", **(options | {"word_reader": None}))

    def test_word_folder_search_returns_exact_table_cell_and_rejects_changed_source(self):
        from jarvis.file_changes import read_document_preview, read_folder_search, select_folder_search
        from jarvis.file_documents import LocalStructuredPreview, SourceValue
        from jarvis.file_identity import FileObservationError

        path = self.root / "spec.docx"
        path.write_bytes(b"word")
        class WordReader(LocalStructuredPreview):
            def supports(self, path):
                return path.suffix == ".docx"

        reader = WordReader(lambda *_: (
            SourceValue("body:block:1:paragraph", "Membrane 10 cm"),
            SourceValue("body:block:2:row:2:column:3", "Membrane 15 cm, only if dry."),
        ))
        request = select_folder_search(self.root, "membrane 15 cm", suffix=".docx", word_reader=reader)
        report = read_folder_search(request)
        coordinate = "b\u00f6l\u00fcm 2, tablo sat\u0131r 2, s\u00fctun 3"
        self.assertIn(f"spec.docx ({coordinate})", report)
        self.assertIn("Word", report)
        self.assertEqual(len(request.entries), 1)
        entry = request.entries[0]
        self.assertEqual(read_document_preview(entry), f"spec.docx ({coordinate})\nMembrane 15 cm, only if dry.")
        path.write_bytes(b"changed word")
        with self.assertRaises(FileObservationError):
            read_document_preview(entry)

    def test_pdf_folder_search_agreed_alternatives_show_each_source_once(self):
        from jarvis.file_changes import read_document_preview, read_folder_search, select_folder_search
        from jarvis.file_documents import PdfTextMatches, SourceValue
        from jarvis.file_identity import FileObservationError

        docs = {
            "a": "Fire stopping system: cable openings are sealed with intumescent mastic.",
            "b": "Firestop sealant inspection at the electrical riser.",
            "c": "Installation notes: ordinary silicone sealant for bathrooms.",
        }
        for name in docs:
            (self.root / (name + ".pdf")).write_bytes(name.encode("ascii"))
        calls = []
        def search(raw, query):
            name = raw.decode("ascii")
            calls.append((name, query))
            self.assertIsInstance(query, tuple)
            value = docs[name]
            index = next((i for i, phrase in enumerate(query) if phrase in value.lower()), None)
            rows = (SourceValue("page:2", value, "text"),) if index is not None else ()
            return index if index is not None else 0, PdfTextMatches(rows, 2, 0, False)

        query = "kablo ge\u00e7i\u015finde yang\u0131n durdurucu"
        approved = ("intumescent mastic", "firestop sealant")
        selected = select_folder_search(self.root, query, suffix=".pdf", pdf_search=search,
                                        alternative_phrases=approved)
        result = read_folder_search(selected)
        self.assertIn("2 aday dosya", result)
        self.assertNotIn("2 eşleşen dosya", result)
        self.assertIn("Yalnız PDF metin katmanı arandı; OCR yapılmadı.", result)
        self.assertIn("a.pdf (sayfa 2)", result)
        self.assertIn("b.pdf (sayfa 2)", result)
        self.assertIn("intumescent mastic", result)
        self.assertIn("firestop sealant", result)
        self.assertNotIn("c.pdf", result)
        self.assertEqual(len(selected.entries), 2)
        self.assertIn("cable openings", read_document_preview(selected.entries[0]))
        self.assertEqual(len(calls), 3)
        for suffix, terms in ((".txt", approved), (".pdf", ("dup", "DUP")),
                              (".pdf", ("a", "b", "c"))):
            with self.subTest(suffix=suffix, terms=terms), self.assertRaises(FileObservationError):
                select_folder_search(self.root, query, suffix=suffix, pdf_search=search,
                                     alternative_phrases=terms)

    def test_pdf_folder_search_discloses_what_was_not_covered(self):
        from jarvis.file_changes import read_folder_search, select_folder_search
        from jarvis.file_documents import PdfTextMatches, SourceValue

        self.make("0-large.pdf", b"x" * (2 * 1024 * 1024 + 1))
        for index in range(1, 6):
            self.make(f"{index}.pdf", str(index).encode("ascii"))
        self.make("other.txt", b"target")
        calls = []

        def search(raw, query):
            calls.append(raw)
            rows = (SourceValue("page:1", "target", "text"),) if raw == b"5" else ()
            return PdfTextMatches(rows, 1, 0, False)

        selected = select_folder_search(self.root, "target", suffix=".pdf", pdf_search=search)
        result = read_folder_search(selected)
        self.assertEqual(calls, [b"1", b"2", b"3", b"4"])
        self.assertEqual(selected.entries, ())
        self.assertIn("0 e\u015fle\u015fen dosya, 4 okunan dosya, 2 atlanan \u00f6\u011fe", result)
        self.assertIn("1 PDF boyut s\u0131n\u0131r\u0131 (2 MiB), 1 PDF dosya s\u0131n\u0131r\u0131 (4)", result)
        self.assertIn("Tarama eksik; atlanan \u00f6\u011feler i\u00e7in sonu\u00e7 bilinmiyor.", result)

    def test_plain_text_search_finds_wrapped_clause_without_crossing_paragraphs_or_csv_rows(self):
        from jarvis.file_changes import read_folder_search, select_folder_search

        raw = b"Title\r\n7.3 Su gecirmez\r\n   membran duvar\r\n dibinde 15 cm.\r\n"
        target = self.make("sartname.txt", raw)
        self.make("different-paragraph.txt", b"Su gecirmez\n  \nmembran duvar dibinde")
        self.make("different-record.csv", b"Su gecirmez\nmembran duvar dibinde")
        result = read_folder_search(select_folder_search(self.root, "su gecirmez membran duvar dibinde"))
        self.assertIn("sartname.txt (sat\u0131r 2)", result)
        self.assertNotIn("different-paragraph.txt", result)
        self.assertNotIn("different-record.csv", result)
        self.assertNotIn("15 cm", result)
        self.assertEqual(target.read_bytes(), raw)

    def test_folder_search_can_find_clause_beyond_preview_without_displaying_contents(self):
        from jarvis.file_changes import read_folder_search, select_folder_search
        from jarvis.file_documents import select_text_preview, read_text_preview

        data = b"General terms.\n" * 1600 + b"7.3 Membrane goes 15 cm up the wall."
        target = self.make("spec.txt", data)
        self.make("unreadable.txt", b"\xff")
        self.make("unsupported.pdf", b"%PDF")
        result = read_folder_search(select_folder_search(self.root, "membrane goes"))
        self.assertIn("spec.txt (sat\u0131r 1601)", result)
        self.assertIn("Tarama eksik", result)
        self.assertNotIn("15 cm", result)
        with self.assertRaises(FileObservationError):
            read_text_preview(select_text_preview(target))
        self.assertEqual(target.read_bytes(), data)

    def test_folder_search_marks_budget_exhaustion_and_does_not_claim_full_coverage(self):
        from jarvis.file_changes import read_folder_search, select_folder_search

        filler = b"x" * (128 * 1024)
        for n in range(8):
            self.make(f"{n}.txt", filler)
        self.make("9.txt", b"only hit")
        result = read_folder_search(select_folder_search(self.root, "only hit"))
        self.assertIn("0 e\u015fle\u015fen dosya, 8 okunan dosya, 1 atlanan \u00f6\u011fe", result)
        self.assertIn("Tarama eksik", result)

    def test_word_and_pdf_required_phrases_do_not_mix_source_coordinates(self):
        from jarvis.file_changes import read_document_preview, read_folder_search, select_folder_search
        from jarvis.file_documents import LocalStructuredPreview, SourceValue

        for name in ("a.pdf", "b.docx", "c.docx", "d.docx"):
            self.make(name, name.encode())

        class WordReader(LocalStructuredPreview):
            def supports(self, path):
                return path.suffix == ".docx"

        sources = {
            b"b.docx": (SourceValue("body:block:3:row:2:column:1", "November electricity consumption: 82 kWh."),),
            b"c.docx": (SourceValue("body:block:4:row:2:column:1", "November"),
                        SourceValue("body:block:4:row:2:column:2", "Electricity consumption: 51 kWh.")),
            b"d.docx": (SourceValue("body:block:2:paragraph", "November electricity price."),
                        SourceValue("body:block:3:paragraph", "December electricity consumption.")),
        }
        request = select_folder_search(self.root, "November", suffix=(".pdf", ".docx"),
                                       pdf_search=lambda *_: self.fail("no relaxed fallback"),
                                       pdf_index_read=lambda _: ("November electricity consumption: 137 kWh.",),
                                       word_reader=WordReader(lambda _, raw: sources[raw]),
                                       required_phrase="electricity consumption")
        result = read_folder_search(request)
        self.assertEqual([entry.file.path.name for entry in request.entries], ["a.pdf", "b.docx"])
        self.assertIn("82 kWh", read_document_preview(request.entries[1]))
        self.assertNotIn("c.docx", result)
        self.assertNotIn("d.docx", result)

    def test_pdf_text_range_uses_only_requested_pages_and_labels_missing_text(self):
        from jarvis.file_documents import LocalStructuredPreview
        source = self.make("range.pdf", b"test source")
        calls = []

        def selected(raw, first, last):
            calls.append((raw, first, last))
            return ("Original late page", None)

        reader = LocalStructuredPreview(lambda *_: self.fail("no preview fallback"),
                                        pdf_range_read=selected)
        result = reader.select_pdf_range(source, 199, 200).read()
        self.assertEqual(calls, [(b"test source", 199, 200)])
        self.assertIn("Sayfa 199: Original late page", result)
        self.assertIn("Sayfa 200: [Metin okunamad", result)
        self.assertNotIn("Sayfa 198", result)
        with self.assertRaises(FileObservationError):
            reader.select_summary(source, whole_pdf=True)
        incomplete = LocalStructuredPreview(lambda *_: (),
                                            pdf_range_read=lambda *_: ("one",))
        with self.assertRaisesRegex(FileObservationError, "pdf_text_range_incomplete"):
            incomplete.select_pdf_range(source, 199, 200).read()

    def test_pdf_text_range_preserves_page_content_and_rejects_partial_reads(self):
        from jarvis.file_documents import LocalStructuredPreview
        src = self.make("source.pdf", b"generated")
        pages = tuple(f"Original page {i:03}." for i in range(1, 199)) + (
            "Only if the surface is dry.\nDo not apply otherwise.", "Keep a 15 cm overlap.",
        )
        reader = LocalStructuredPreview(lambda *_: self.fail("no single-page decoder"),
                                        pdf_folder_index=lambda _: pages)
        shown = reader.select_pdf_range(src, 199, 200).read()
        self.assertIn("199: Only if the surface is dry.\nDo not apply otherwise.", shown)
        self.assertIn("200: Keep a 15 cm overlap.", shown)
        self.assertNotIn("Original page 198", shown)
        for first, last in ((0, 1), (2, 1), (True, 1), (1, 9), (200, 201)):
            with self.assertRaises(FileObservationError):
                reader.select_pdf_range(src, first, last)
        short = LocalStructuredPreview(lambda *_: (), pdf_folder_index=lambda _: ("one",))
        with self.assertRaises(FileObservationError):
            short.select_pdf_range(src, 1, 2).read()
        def change(_):
            src.write_bytes(b"changed")
            return pages
        changing = LocalStructuredPreview(lambda *_: (), pdf_folder_index=change)
        with self.assertRaisesRegex(FileObservationError, "selection_changed"):
            changing.select_pdf_range(src, 199, 200).read()

    def test_pdf_search_requires_both_phrases_on_same_line(self):
        from jarvis.file_changes import read_folder_search, read_document_preview, select_folder_search
        for name in ("a", "b", "c", "d"):
            (self.root / f"{name}.pdf").write_bytes(name.encode())
        pages = {b"a": ("November electricity consumption: 137 kWh.",),
                 b"b": ("November electricity price: 5 EUR.", "December electricity consumption: 719 kWh."),
                 b"c": ("November electricity price: 1 EUR.\nElectricity consumption: 13 kWh.",),
                 b"d": ("Novemberish electricity consumption: 12 kWh.",)}
        request = select_folder_search(self.root, "November", suffix=".pdf",
                                       pdf_search=lambda *_: self.fail("no relaxed fallback"),
                                       pdf_index_read=pages.__getitem__, required_phrase="electricity consumption")
        result = read_folder_search(request)
        self.assertEqual([x.file.path.name for x in request.entries], ["a.pdf"])
        self.assertIn("November electricity consumption: 137 kWh.", read_document_preview(request.entries[0]))
        self.assertNotIn("b.pdf", result)
        (self.root / "a.pdf").write_bytes(b"replaced")
        with self.assertRaises(FileObservationError):
            read_document_preview(request.entries[0])

    def test_pdf_two_phrase_search_keeps_distinct_quotes_on_the_same_page(self):
        from jarvis.file_changes import read_document_preview, read_folder_search, select_folder_search

        self.make("spec.pdf", b"source")
        first = "3.4.3 Remove masking tape within 10 minutes."
        second = "3.5.1 Remove masking tape after 5 to 10 minutes; leave no marks."
        other = "3.6 Remove tape from the outer surface."
        request = select_folder_search(self.root, "masking tape", suffix=".pdf",
            pdf_search=lambda *_: self.fail("no relaxed fallback"),
            pdf_index_read=lambda raw: ("Contents.", "\n".join((first, other, second, second))),
            required_phrase="minutes")
        result = read_folder_search(request)
        self.assertEqual([entry.match.page for entry in request.entries], [2, 2])
        self.assertEqual([entry.match.quote for entry in request.entries], [first, second])
        self.assertIn(first, result)
        self.assertIn(second, result)
        self.assertNotIn(other, result)
        self.assertIn(second, read_document_preview(request.entries[1]))

    def test_pdf_two_phrase_search_keeps_short_quotes_around_oversize_hits(self):
        from jarvis.file_changes import read_document_preview, read_folder_search, select_folder_search

        self.make("spec.pdf", b"source")
        first = "Remove masking tape within 10 minutes."
        last = "Remove masking tape after 5 minutes."
        oversize = "Remove masking tape after 7 minutes; " + ("padding " * 40)
        for lines, expected in (((first, oversize, last), [first, last]), ((oversize,), [])):
            with self.subTest(expected=expected):
                request = select_folder_search(self.root, "masking tape", suffix=".pdf",
                    pdf_search=lambda *_: self.fail("no relaxed fallback"),
                    pdf_index_read=lambda raw: ("\n".join(lines),),
                    required_phrase="minutes")
                result = read_folder_search(request)
                self.assertEqual([entry.match.quote for entry in request.entries], expected)
                self.assertIn("1 PDF e\u015fle\u015fmesi al\u0131nt\u0131 s\u0131n\u0131r\u0131 nedeniyle g\u00f6sterilmedi.", result)
                self.assertNotIn(oversize.strip(), result)
                for entry in request.entries:
                    self.assertIn(entry.match.quote, read_document_preview(entry))

    def test_pdf_search_result_page_context_is_bound_to_original_match(self):
        from dataclasses import replace
        from jarvis.file_changes import ListedFile, PdfMatch, read_document_preview, select_folder_preview
        from jarvis.file_identity import select_file
        from hashlib import sha256

        path = self.make("spec.pdf", b"selected")
        quote = "Test slump for each design mix in"
        digest = sha256(b"selected").hexdigest()
        entry = ListedFile(select_folder_preview(path.parent), select_file(path), PdfMatch(2, quote, digest))
        selected = replace(entry, pdf_page_index=lambda raw: (
            "Do not show the first page.", quote + "\naccordance with ASTM C143/C143M.", "Do not show the third page."))
        text = read_document_preview(selected)
        self.assertIn("spec.pdf (sayfa 2)", text)
        self.assertIn(quote + "\naccordance", text)
        self.assertIn("C143/C143M", text)
        self.assertNotIn("Do not show", text)
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(FileObservationError, "selection_changed"):
            read_document_preview(selected)

    def test_pdf_search_result_partial_page_and_isolation_failures_are_distinct(self):
        from dataclasses import replace
        from jarvis.file_changes import ListedFile, PdfMatch, read_document_preview, select_folder_preview
        from jarvis.file_documents import DocumentIsolationUnavailable
        from jarvis.file_identity import select_file
        from hashlib import sha256

        path = self.make("spec.pdf", b"selected")
        quote = "Test slump for each design mix in"
        digest = sha256(b"selected").hexdigest()
        entry = ListedFile(select_folder_preview(path.parent), select_file(path), PdfMatch(2, quote, digest))
        partial = replace(entry, pdf_page_index=lambda raw: ("", quote))
        text = read_document_preview(partial)
        self.assertIn(quote, text)
        self.assertIn("tam okunamad", text)

        def unavailable(raw):
            raise DocumentIsolationUnavailable()

        with self.assertRaises(DocumentIsolationUnavailable):
            read_document_preview(replace(entry, pdf_page_index=unavailable))

    def test_pdf_search_preview_reads_only_selected_page_when_whole_pdf_is_unreadable(self):
        from dataclasses import replace
        from jarvis.file_changes import read_document_preview, read_folder_search, select_folder_search
        from jarvis.file_documents import PdfTextMatches, SourceValue

        target = self.make("spec.pdf", b"source")
        request = select_folder_search(self.root, "masking tape", suffix=".pdf",
            pdf_search=lambda raw, query: PdfTextMatches((SourceValue("page:17", "Remove masking tape"),),
                                                      18, 1, False))
        read_folder_search(request)
        calls = []
        def page(raw, number):
            calls.append((raw, number))
            return "Remove masking tape within 10 minutes."
        selection = replace(request.entries[0], pdf_page_read=page,
                            pdf_page_index=lambda raw: self.fail("whole PDF must not be read"))
        self.assertIn("within 10 minutes", read_document_preview(selection))
        self.assertEqual(calls, [(b"source", 17)])
        target.write_bytes(b"changed")
        with self.assertRaisesRegex(FileObservationError, "selection_changed"):
            read_document_preview(selection)
        self.assertEqual(len(calls), 1)

    def test_selected_folder_pdf_search_binds_quote_and_never_reads_nested_files(self):
        from jarvis.file_changes import read_document_preview, read_folder_search, select_folder_search
        from jarvis.file_documents import PdfTextMatches, SourceValue

        target = self.make("revision-b.pdf", b"match")
        self.make("revision-a.pdf", b"partial")
        self.make("ignored.txt", b"match")
        child = self.root / "child"
        child.mkdir()
        (child / "nested.pdf").write_bytes(b"match")
        calls = []
        def search(data, query):
            calls.append((data, query))
            return (PdfTextMatches((SourceValue("page:12", "Basinc testi 30 dakika", "text"),), 12, 0, False)
                    if data == b"match" else PdfTextMatches((), 2, 1, False))
        request = select_folder_search(self.root, "basinc testi", suffix=".pdf", pdf_search=search)
        result = read_folder_search(request)
        self.assertIn("revision-b.pdf (sayfa 12)", result)
        self.assertNotIn("revision-a.pdf", result)
        self.assertIn("1 okunamayan PDF sayfas", result)
        self.assertEqual(sorted(calls), [(b"match", "basinc testi"), (b"partial", "basinc testi")])
        self.assertEqual(read_document_preview(request.entries[0]),
                         "revision-b.pdf (sayfa 12)\nBasinc testi 30 dakika")
        target.write_bytes(b"changed after search")
        with self.assertRaises(FileObservationError):
            read_document_preview(request.entries[0])

    def test_pdf_folder_search_keeps_each_source_page_without_inflating_file_count(self):
        from jarvis.file_changes import read_document_preview, read_folder_search, select_folder_search
        from jarvis.file_documents import PdfTextMatches, SourceValue

        self.make("spec.pdf", b"generated")
        def search(raw, query):
            self.assertEqual((raw, query), (b"generated", "rubber waterstops"))
            return PdfTextMatches((
                SourceValue("page:8", "Rubber waterstops (contents)"),
                SourceValue("page:16", "Rubber waterstops must conform to COE CRD-C 513."),
            ), 22, 0, True)

        request = select_folder_search(self.root, "rubber waterstops", suffix=".pdf", pdf_search=search)
        report = read_folder_search(request)
        self.assertIn("1 eşleşen dosya", report)
        self.assertIn("spec.pdf (sayfa 8)", report)
        self.assertIn("spec.pdf (sayfa 16)", report)
        self.assertIn("PDF sonuç sınırına", report)
        self.assertEqual(tuple(entry.inventory_label for entry in request.entries),
                         ("spec.pdf (sayfa 8)", "spec.pdf (sayfa 16)"))
        self.assertIn("COE CRD-C 513", read_document_preview(request.entries[1]))
        self.assertNotIn("COE CRD-C 513", read_document_preview(request.entries[0]))

    def test_pdf_folder_search_shows_shorter_term_as_candidate_only_after_exact_miss(self):
        from jarvis.file_changes import read_document_preview, read_folder_search, select_folder_search
        from jarvis.file_documents import PdfTextMatches, SourceValue

        target = self.make("spec.pdf", b"generated")
        self.make("decoy.pdf", b"generated-decoy")
        self.make("ignored.txt", b"firestop")
        calls = []

        def search(data, query):
            calls.append((data, query))
            text = "Use firestop at this opening." if data == b"generated" else "Use firestopping materials."
            rows = (SourceValue("page:2", text, "text"),) if query == "firestop" else ()
            return PdfTextMatches(rows, 2, 0, False)

        request = select_folder_search(self.root, "firestop cable penetration", suffix=".pdf", pdf_search=search)
        report = read_folder_search(request)
        self.assertEqual([query for _, query in calls],
                         ["firestop cable penetration"] * 2 + ["firestop"] * 2)
        self.assertIn("0 e\u015fle\u015fen dosya", report)
        self.assertIn("firestop", report)
        self.assertIn("spec.pdf (sayfa 2)", report)
        self.assertNotIn("Use firestop", report)
        self.assertNotIn("decoy.pdf", report)
        self.assertEqual(read_document_preview(request.entries[0]),
                         "spec.pdf (sayfa 2)\nUse firestop at this opening.")
        target.write_bytes(b"new revision")
        with self.assertRaises(FileObservationError):
            read_document_preview(request.entries[0])
        calls.clear()
        request = select_folder_search(self.root, "firestop 15 cm", suffix=".pdf", pdf_search=search)
        read_folder_search(request)
        self.assertEqual([query for _, query in calls], ["firestop 15 cm"] * 2)
        self.assertEqual(request.entries, ())

    def test_pdf_folder_search_requires_explicit_filter_and_stops_on_isolation_failure(self):
        from jarvis.file_changes import read_folder_search, select_folder_search
        from jarvis.file_documents import DocumentIsolationUnavailable
        self.make("first.pdf", b"generated")
        self.make("second.pdf", b"also generated")
        self.make("normal.txt", b"inspection")
        calls = []
        def broken(data, query):
            calls.append(data)
            raise DocumentIsolationUnavailable("offline reader unavailable")
        with self.assertRaises(FileObservationError):
            select_folder_search(self.root, "inspection", suffix=".pdf")
        read_folder_search(select_folder_search(self.root, "inspection", pdf_search=broken))
        self.assertEqual(calls, [])
        with self.assertRaises(DocumentIsolationUnavailable):
            read_folder_search(select_folder_search(self.root, "inspection", suffix=".pdf", pdf_search=broken))
        self.assertEqual(calls, [b"generated"])

    def test_selected_revision_comparison_cites_both_and_never_guesses_on_missing_evidence(self):
        from jarvis.document_report import select_revision_comparison
        from jarvis.file_documents import LocalStructuredPreview, PdfTextMatches, SourceValue

        old = self.make("old.pdf", b"old")
        new = self.make("new.pdf", b"new")
        missing = self.make("scan.pdf", b"scan")
        def search(raw, query):
            self.assertEqual(query, "kenar payi")
            if raw == b"scan":
                return PdfTextMatches((), 2, 2, False)
            value = "15" if raw == b"old" else "20"
            return PdfTextMatches((SourceValue("page:2", f"Kenar payi {value} cm.", "text"),), 2, 0, False)
        reader = LocalStructuredPreview(None, pdf_folder_search=search)
        result = select_revision_comparison((old, new), "Kenar payi", reader=reader).read()
        self.assertIn("Eski: old.pdf (sayfa 2)\nKenar payi 15 cm.", result)
        self.assertIn("Yeni: new.pdf (sayfa 2)\nKenar payi 20 cm.", result)
        self.assertIn("metin farkl", result)
        partial = select_revision_comparison((old, missing), "Kenar payi", reader=reader).read()
        self.assertIn("2 sayfa okunamad", partial)
        self.assertIn("sonucu bilinmiyor", partial)
        self.assertNotIn("metin farkl", partial)
        self.assertNotIn("metin ayn", partial)
        with self.assertRaises(FileObservationError):
            select_revision_comparison((old, old), "Kenar payi", reader=reader)

    def test_word_revision_comparison_ignores_tables_and_refuses_ambiguous_paragraphs(self):
        from jarvis.document_report import select_revision_comparison
        from jarvis.file_documents import SourceValue

        old = self.make("earlier.docx", b"old")
        new = self.make("later.docx", b"new")
        ambiguous = self.make("ambiguous.docx", b"more")
        from jarvis.file_documents import LocalStructuredPreview

        class WordPreview(LocalStructuredPreview):
            def supports(self, path):
                return Path(path).suffix == ".docx"

        def decode(suffix, raw):
            self.assertEqual(suffix, ".docx")
            text = "15" if raw == b"old" else "20"
            rows = (SourceValue("body:block:2:text", f"Kenar payi {text} cm.", "text"),
                    SourceValue("body:block:3:table", "Kenar payi 99 cm.", "text"))
            if raw == b"more":
                rows += (SourceValue("body:block:4:paragraph", "Kenar payi 30 cm.", "text"),)
            return rows

        reader = WordPreview(decode)
        result = select_revision_comparison((old, new), "Kenar payi", reader=reader).read()
        self.assertIn("Eski: earlier.docx (b\u00f6l\u00fcm 2)\nKenar payi 15 cm.", result)
        self.assertIn("Yeni: later.docx (b\u00f6l\u00fcm 2)\nKenar payi 20 cm.", result)
        self.assertNotIn("99 cm", result)
        unsure = select_revision_comparison((old, ambiguous), "Kenar payi", reader=reader).read()
        self.assertIn("birden fazla b\u00f6l\u00fcm e\u015fle\u015fti", unsure)
        self.assertIn("sonucu bilinmiyor", unsure)
        self.assertNotIn("metin farkl", unsure)

    def test_revision_comparison_preserves_late_conditions_within_preview_budget(self):
        from jarvis.document_report import select_revision_comparison
        from jarvis.file_documents import LocalStructuredPreview, SourceValue, valid_text_preview

        old = self.make("long-old.docx", b"old")
        new = self.make("long-new.docx", b"new")

        class WordPreview(LocalStructuredPreview):
            def supports(self, path):
                return path.suffix == ".docx"

        def compare(repetitions, *, equal=False):
            def decode(suffix, raw):
                value = "15" if raw == b"old" or equal else "20"
                text = "Bindirme: " + ("Özel teknik şartlar geçerlidir. " * repetitions)
                text += f"Yalnız kuru yüzeyde {value} cm."
                return (SourceValue("body:block:2:paragraph", text),)
            return select_revision_comparison((old, new), "Bindirme", reader=WordPreview(decode)).read()

        self.assertIn("metin aynı", compare(1, equal=True))
        full = compare(12)
        self.assertIn("Yalnız kuru yüzeyde 15 cm.", full)
        self.assertIn("Yalnız kuru yüzeyde 20 cm.", full)
        self.assertIn("metin farklı", full)
        limited = compare(240)
        self.assertTrue(valid_text_preview(limited))
        self.assertIn("kısaltıldı", limited)
        self.assertNotIn("metin aynı", limited)

    def test_pdf_revision_overview_reports_only_text_differences_with_page_sources(self):
        from jarvis.document_report import select_revision_comparison
        from jarvis.file_documents import LocalStructuredPreview

        old = self.make("old.pdf", b"old")
        new = self.make("new.pdf", b"new")
        shared = tuple(f"Unchanged section {page}" for page in range(1, 200))
        old_line = "Overlap 15 cm, only on a dry surface."
        new_line = "Do not allow overlap on a wet surface."
        pages = {b"old": (*shared, old_line), b"new": (shared[-1], *shared[:-1], new_line)}
        reader = LocalStructuredPreview(lambda *_: self.fail("not a preview read"),
                                        pdf_folder_index=pages.__getitem__)
        result = select_revision_comparison((old, new), "", reader=reader).read()
        self.assertIn("200/200", result)
        self.assertIn("old.pdf (sayfa 200)\n" + old_line, result)
        self.assertIn("new.pdf (sayfa 200)\n" + new_line, result)
        self.assertNotIn("Unchanged section", result)
        self.assertIn("OCR", result)
        self.assertIn("s\u0131ra", result)

    def test_pdf_revision_overview_never_calls_an_incomplete_comparison_equal(self):
        from jarvis.document_report import select_revision_comparison
        from jarvis.file_documents import LocalStructuredPreview

        old = self.make("old.pdf", b"old")
        new = self.make("new.pdf", b"new")
        pages = {b"old": ("Section 1.",), b"new": ("Section 1.", "")}
        reader = LocalStructuredPreview(lambda *_: self.fail("not a preview read"),
                                        pdf_folder_index=pages.__getitem__)
        result = select_revision_comparison((old, new), "", reader=reader).read()
        self.assertIn("sonucu bilinmiyor", result)
        self.assertNotIn("fark bulunmad", result)

    def test_pdf_revision_overview_rechecks_the_first_source_after_reading_the_second(self):
        from jarvis.document_report import select_revision_comparison
        from jarvis.file_documents import LocalStructuredPreview

        old = self.make("old.pdf", b"old")
        new = self.make("new.pdf", b"new")

        def index(raw):
            if raw == b"new":
                old.write_bytes(b"changed while reading the other file")
            return ("Section 1.",)

        reader = LocalStructuredPreview(lambda *_: self.fail("not a preview read"), pdf_folder_index=index)
        with self.assertRaisesRegex(FileObservationError, "selection_changed"):
            select_revision_comparison((old, new), "", reader=reader).read()

    def test_pdf_revision_comparison_does_not_infer_full_clause_equality(self):
        from jarvis.document_report import select_revision_comparison
        from jarvis.file_documents import LocalStructuredPreview, PdfTextMatches, SourceValue

        old = self.make("excerpt-old.pdf", b"old")
        new = self.make("excerpt-new.pdf", b"new")

        def search(raw, query):
            return PdfTextMatches((SourceValue("page:1", "Pressure test 15 cm."),), 1, 0, False)

        result = select_revision_comparison((old, new), "Pressure test",
                                            reader=LocalStructuredPreview(None, pdf_folder_search=search)).read()
        self.assertIn("tam maddenin aynı olup olmadığı bilinmiyor", result)
        self.assertNotIn("metin aynı", result)

    def test_mixed_format_revision_compares_verified_paragraph_and_pdf_page_in_either_order(self):
        from jarvis.document_report import select_revision_comparison
        from jarvis.file_documents import LocalStructuredPreview, PdfTextMatches, SourceValue

        class Reader(LocalStructuredPreview):
            def supports(self, path):
                return path.suffix == ".docx" or super().supports(path)

        word = self.make("word.docx", b"word")
        pdf = self.make("pdf.pdf", b"pdf")
        scan = self.make("scan.pdf", b"no text")
        def word_preview(suffix, raw):
            return (SourceValue("body:block:1:paragraph", "Bindirme 15 cm."),)
        def pdf_search(raw, query):
            self.assertEqual(query, "bindirme")
            if raw == b"no text":
                return PdfTextMatches((), 1, 1, False)
            return PdfTextMatches((SourceValue("page:4", "Bindirme 20 cm."),), 4, 0, False)
        reader = Reader(word_preview, pdf_folder_search=pdf_search)
        for paths, old, new in (((word, pdf), "word.docx (bölüm 1)", "pdf.pdf (sayfa 4)"),
                                ((pdf, word), "pdf.pdf (sayfa 4)", "word.docx (bölüm 1)")):
            with self.subTest(paths=paths):
                result = select_revision_comparison(paths, "Bindirme", reader=reader).read()
                self.assertIn(f"Eski: {old}", result)
                self.assertIn(f"Yeni: {new}", result)
                self.assertIn("Bindirme 15 cm.", result)
                self.assertIn("Bindirme 20 cm.", result)
                self.assertIn("metin farklı", result)
        incomplete = select_revision_comparison((word, scan), "Bindirme", reader=reader).read()
        self.assertIn("sonucu bilinmiyor", incomplete)
        self.assertNotIn("metin farklı", incomplete)
        with self.assertRaises(FileObservationError):
            select_revision_comparison((word, pdf), "", reader=reader)

    def test_revision_cites_word_table_cells_without_guessing_ambiguous_matches(self):
        from jarvis.document_report import select_revision_comparison
        from jarvis.file_documents import LocalStructuredPreview, SourceValue

        class Reader(LocalStructuredPreview):
            def supports(self, path):
                return path.suffix == ".docx"

        old = self.make("old.docx", b"old")
        new = self.make("new.docx", b"new")
        ambiguous = self.make("ambiguous.docx", b"ambiguous")

        def decode(suffix, raw):
            if raw == b"old":
                return (SourceValue("body:block:2:row:1:column:3", "Overlap 15 cm, only when dry."),)
            result = (SourceValue("body:block:4:row:2:column:3", "Overlap 20 cm, only when dry."),)
            if raw == b"ambiguous":
                result += (SourceValue("body:block:5:paragraph", "Overlap 25 cm."),)
            return result

        reader = Reader(decode)
        result = select_revision_comparison((old, new), "overlap", reader=reader).read()
        self.assertIn("old.docx (b\u00f6l\u00fcm 2, tablo sat\u0131r 1, s\u00fctun 3)", result)
        self.assertIn("new.docx (b\u00f6l\u00fcm 4, tablo sat\u0131r 2, s\u00fctun 3)", result)
        self.assertIn("Overlap 15 cm, only when dry.", result)
        self.assertIn("Overlap 20 cm, only when dry.", result)
        uncertain = select_revision_comparison((old, ambiguous), "overlap", reader=reader).read()
        self.assertIn("sonucu bilinmiyor", uncertain)
        self.assertNotIn("metin farkl", uncertain)

    def test_word_revision_overview_cites_changed_paragraphs_without_mistaking_shift_for_edit(self):
        from jarvis.document_report import select_revision_comparison
        from jarvis.file_documents import LocalStructuredPreview, SourceValue

        class Reader(LocalStructuredPreview):
            def supports(self, path):
                return path.suffix == ".docx"

        old = self.make("old.docx", b"old")
        new = self.make("new.docx", b"new")
        texts = {b"old": ((1, "Kapsam."), (2, "Bindirme 15 cm."), (3, "Yüzey kuru olmalı.")),
                 b"new": ((1, "Kapsam."), (2, "Yeni başlık."), (3, "Bindirme 20 cm."),
                           (4, "Yüzey kuru olmalı."))}
        def decode(suffix, raw):
            return tuple(SourceValue(f"body:block:{n}:paragraph", text) for n, text in texts[raw]) + (
                SourceValue("body:block:6:row:1:column:1", "Tablo farkı: " + raw.decode()),)

        reader = Reader(decode)
        request = select_revision_comparison((old, new), "", reader=reader)
        result = request.read()
        self.assertIn("Eski: old.docx (bölüm 2)\nBindirme 15 cm.", result)
        self.assertIn("Yeni: new.docx (bölüm 3)\nBindirme 20 cm.", result)
        self.assertIn("Yeni: new.docx (bölüm 2)\nYeni başlık.", result)
        self.assertNotIn("Yüzey kuru", result)
        self.assertNotIn("Kapsam.", result)
        self.assertNotIn("Tablo farkı", result)
        self.assertIn("önizleme", result)
        with self.assertRaises(FileObservationError):
            new.write_bytes(b"replacement")
            request.read()

    def test_selected_pdf_search_labels_the_verified_source_without_its_path(self):
        from jarvis.file_documents import LocalStructuredPreview

        path = self.make("spec.pdf", b"generated fixture marker")
        self.make("neighbor.pdf", b"different version")
        body = "page:2: 7.3 Membrane 15 cm"

        def search(source, query):
            self.assertEqual((source.path, query), (path, "membrane"))
            return body

        reader = LocalStructuredPreview(lambda *_: self.fail("not a preview read"), search)
        result = reader.select_pdf(path, " membrane ").read()
        self.assertEqual(result, "spec.pdf\n" + body)
        self.assertNotIn(str(path.parent), result)
        self.assertNotIn("neighbor.pdf", result)

    def test_csv_cells_and_digest(self):
        raw = 'ad,değer\r\n"iki\nsatır",12\r\n'.encode()
        path = self.make("tablo.csv", raw)
        result = read_document(select_file(path), byte_budget=len(raw))
        self.assertEqual(result.digest, sha256(raw).hexdigest())
        self.assertEqual([(v.location, v.text) for v in result.values],
                         [("record:1:column:1", "ad"), ("record:1:column:2", "değer"),
                          ("record:2:column:1", "iki\nsatır"), ("record:2:column:2", "12")])
        self.assertEqual(path.read_bytes(), raw)

    def test_changed_selection_rejected(self):
        path = self.make("old.txt", b"old")
        selected = select_file(path)
        path.rename(self.root / "previous.txt")
        path.write_bytes(b"new")
        with self.assertRaisesRegex(FileObservationError, "selection_changed"):
            read_document(selected, byte_budget=3)
        self.assertEqual(path.read_bytes(), b"new")

    def test_inventory_and_multi_file_partial_results(self):
        raw = "Türkçe\nikinci".encode()
        first = self.make("a.txt", raw)
        second = self.make("b.txt", raw)
        invalid = self.make("c.txt", b"\xff")
        unsupported = self.make("d.pdf", b"%PDF")
        (self.root / "subfolder").mkdir()
        files, rejected = inventory(self.root)
        self.assertEqual([f.path for f in files], [first, second, invalid, unsupported])
        self.assertEqual(rejected, (("subfolder", "not_regular_file"),))
        a, b, c, d = read_documents(files, byte_budget=sum(f.size for f in files))
        self.assertEqual(a.digest, b.digest)
        self.assertNotEqual(a.source.path, b.source.path)
        self.assertEqual(a.values[1].location, "line:2")
        self.assertIsInstance(c, ReadFailure)
        self.assertEqual(c.reason, "unreadable_text")
        self.assertIsInstance(d, ReadFailure)
        self.assertEqual(d.reason, "unsupported_format")

    def test_budget_and_untrusted_paths(self):
        path = self.make("one.txt", b"1234")
        selected = select_file(path)
        with self.assertRaisesRegex(FileObservationError, "budget_exceeded"):
            read_document(selected, byte_budget=3)
        with self.assertRaisesRegex(FileObservationError, "absolute_selection_required"):
            select_file(Path("one.txt"))
        with self.assertRaisesRegex(FileObservationError, "not_regular_file"):
            select_file(self.root)
        with self.assertRaisesRegex(FileObservationError, "selection_required"):
            read_document(path, byte_budget=4)
        a, b = read_documents((selected, selected), byte_budget=4)
        self.assertEqual(a.values[0].text, "1234")
        self.assertEqual(b.reason, "budget_exceeded")

    def test_bad_csv_is_not_empty_success(self):
        path = self.make("bad.csv", b'a,"unfinished')
        with self.assertRaisesRegex(FileObservationError, "unreadable_text"):
            read_document(select_file(path), byte_budget=100)

    @unittest.skipUnless(sys.platform == "win32", "real Windows read handle")
    def test_native_read_rejects_live_writer_and_reads_after_release(self):
        path = self.make("selected.txt", b"source")
        selected = select_file(path)
        with path.open("r+b") as writer:
            with self.assertRaises(FileObservationError):
                read_document(selected, byte_budget=100)
        observed = read_document(select_file(path), byte_budget=100)
        self.assertEqual(observed.digest, sha256(b"source").hexdigest())
        self.assertEqual(observed.values[0].text, "source")
