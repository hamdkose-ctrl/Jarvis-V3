"""Opt-in local document search index. Derived candidates, never evidence or authority."""
from pathlib import Path
from stat import S_ISDIR, S_ISREG
import sqlite3

from .file_documents import FileObservationError, _checked_stat
from .document_runtime.package_verification import GUEST_SHA256


class DocumentFolderIndex:
    """One bounded folder per profile; no document bodies or quotes stored."""

    def __init__(self, path, folder, kind):
        if kind not in (".docx", ".xlsx", ".pdf", ".pdf+.docx", ".pdf:ocr-pages"):
            raise FileObservationError("invalid_document_index_kind")
        self.path = Path(path)
        self.scope = (str(folder.path), str(folder.device), str(folder.inode), GUEST_SHA256 + ":" + kind)
        self.db = None
        self.visited = set()
        self.eliminated = 0
        self.incomplete = 0
        self._purge_pending = False

    def __enter__(self):
        try:
            if not self.path.is_absolute() or self.path.name != "document-index.sqlite3":
                raise FileObservationError("invalid_document_index_path")
            for parent in reversed(self.path.parents):
                if not S_ISDIR(_checked_stat(parent).st_mode):
                    raise FileObservationError("invalid_document_index_path")
            for suffix in ("", "-journal", "-wal", "-shm"):
                path = self.path.with_name(self.path.name + suffix)
                try:
                    info = _checked_stat(path)
                except FileNotFoundError:
                    continue
                if not S_ISREG(info.st_mode):
                    raise FileObservationError("invalid_document_index_path")
            # There is no sync/cloud writer and no WAL. This is a derived index.
            self.db = sqlite3.connect(self.path, timeout=2.0)
            self.db.execute("PRAGMA journal_mode=DELETE")
            self.db.execute("PRAGMA secure_delete=ON")
            self.db.execute("BEGIN IMMEDIATE")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2, 3):
                raise FileObservationError("unsupported_document_index_version")
            if version in (1, 2):
                # Replace legacy coverage and discard any old FTS tombstones.
                for table in ("lex", "files", "scope"):
                    self.db.execute("DROP TABLE " + table)
            self.db.execute("CREATE TABLE IF NOT EXISTS scope (path TEXT, device TEXT, inode TEXT, reader TEXT)")
            self.db.execute("CREATE TABLE IF NOT EXISTS files (id INTEGER PRIMARY KEY, name TEXT UNIQUE, digest TEXT, coverage INTEGER NOT NULL)")
            self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS lex USING fts5(body, content='', contentless_delete=1, tokenize='trigram case_sensitive 1')")
            self._purge_pending = False
            self.db.execute("PRAGMA user_version=3")
            if self.db.execute("SELECT path,device,inode,reader FROM scope").fetchall() != [self.scope]:
                self.clear()
                self.db.execute("INSERT INTO scope VALUES(?,?,?,?)", self.scope)
            return self
        except (sqlite3.Error, OSError) as exc:
            if self.db is not None:
                self.db.close()
            raise FileObservationError("document_index_unavailable") from exc
        except BaseException:
            if self.db is not None:
                self.db.close()
            raise

    def __exit__(self, typ, value, traceback):
        try:
            if typ is None:
                for rowid, name in self.db.execute("SELECT id,name FROM files").fetchall():
                    if name not in self.visited:
                        self._delete(rowid)
                if self._purge_pending:
                    # Contentless-delete uses tombstones, not FTS secure-delete.
                    # Compact before commit; core secure_delete remains enabled.
                    self.db.execute("INSERT INTO lex(lex) VALUES('optimize')")
                self.db.commit()
            else:
                self.db.rollback()
        except sqlite3.Error as exc:
            raise FileObservationError("document_index_unavailable") from exc
        finally:
            self.db.close()

    def _delete(self, rowid):
        self.db.execute("DELETE FROM lex WHERE rowid=?", (rowid,))
        self.db.execute("DELETE FROM files WHERE id=?", (rowid,))
        self._purge_pending = True

    def forget(self, name):
        self.visited.discard(name)
        row = self.db.execute("SELECT id FROM files WHERE name=?", (name,)).fetchone()
        if row is not None:
            self._delete(row[0])

    def clear(self):
        self.db.execute("INSERT INTO lex(lex) VALUES('delete-all')")
        self._purge_pending = False
        self.db.execute("DELETE FROM files")
        self.db.execute("DELETE FROM scope")
        self.visited.clear()

    def current(self, name, digest):
        row = self.db.execute("SELECT id,digest,coverage FROM files WHERE name=?", (name,)).fetchone()
        if (row is None or row[1] != digest or type(row[2]) is not int or not 1 <= row[2] <= 200
                or self.db.execute("SELECT rowid FROM lex WHERE rowid=?", (row[0],)).fetchone() is None):
            return None
        return row

    def known_partial(self, name, digest):
        return self.db.execute("SELECT 1 FROM files WHERE name=? AND digest=? AND coverage=0",
                               (name, digest)).fetchone() is not None

    def misses(self, name, digest, phrases):
        self.visited.add(name)
        row = self.current(name, digest)
        if row is None or any(len(term) < 3 for term in phrases):
            return None
        match = " OR ".join('"' + term.replace('"', '""') + '"' for term in phrases)
        missing = self.db.execute("SELECT rowid FROM lex WHERE lex MATCH ? AND rowid=?",
                                  (match, row[0])).fetchone() is None
        self.eliminated += int(missing)
        return row[2] if missing else None

    def remember(self, name, digest, chunks, *, coverage=1):
        self.visited.add(name)
        row = self.db.execute("SELECT id,digest FROM files WHERE name=?", (name,)).fetchone()
        if row is not None:
            self._delete(row[0])
        rowid = self.db.execute("INSERT INTO files(name,digest,coverage) VALUES(?,?,?)", (name,digest,coverage)).lastrowid
        self.db.execute("INSERT INTO lex(rowid,body) VALUES(?,?)", (rowid, "\n".join(chunks)))
