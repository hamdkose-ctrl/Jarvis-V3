"""Synthetic Windows desktop flow; structured readers remain off at normal startup."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import unittest
from unittest.mock import patch

from jarvis.__main__ import text_session
from jarvis.desktop_session import DesktopSession
from jarvis.recall.memory import Memory
from jarvis.paths import ProfilePaths
from test_pdf_search import make_pdf
from jarvis.document_runtime.wasm_preview_session import observe_read_candidate, search_pdf_fixture, synthetic_preview


NODE = os.environ.get("JARVIS_FIXTURE_NODE")
ASSETS = os.environ.get("JARVIS_FIXTURE_ASSETS")


@unittest.skipUnless(os.name == "nt" and NODE and ASSETS, "verified Windows fixture assets required")
class StructuredDesktopFlowTests(unittest.TestCase):
    def test_selected_pdf_word_and_excel_are_read_exported_and_reopened(self):
        from docx import Document
        from openpyxl import Workbook

        with TemporaryDirectory(prefix="Jarvis15-Structured-Desktop-") as tmp:
            directory = Path(tmp).resolve()
            pdf, docx, xlsx = (directory / name for name in ("spec.pdf", "spec.docx", "meter.xlsx"))
            clause = "7.3 Su gecirmez membran: 15 cm."
            make_pdf(pdf, ["Old value: 5 cm", clause, None], padding=1)
            word = Document()
            word.add_paragraph("Yerel belge")
            word.add_table(rows=1, cols=1).cell(0, 0).text = "15 cm"
            word.save(docx)
            book = Workbook()
            book.active.title = "Energy"
            book.active["D7"] = 137
            book.save(xlsx)
            book.close()
            rows = (
                (pdf, (("page:2", clause),), "Old value: 5 cm"),
                (docx, (("body:block:1:paragraph", "Yerel belge"),
                        ("body:block:2:row:1:column:1", "15 cm")), ""),
                (xlsx, (("Energy!D7", "137"),), ""),
            )
            originals = {source: source.read_bytes() for source, _, _ in rows}
            reader = synthetic_preview(NODE, ASSETS, pdf_page=2, xlsx_sheet="Energy",
                                       xlsx_range=(7, 4, 7, 4), include_docx=True)
            for source, expected, forbidden in rows:
                with self.subTest(format=source.suffix):
                    self._run_window(directory, reader, source, expected, forbidden, originals[source])
            self.assertEqual({source: source.read_bytes() for source in originals}, originals)

            # The separate developer search is not a UI search or a semantic search.
            search = search_pdf_fixture(NODE, ASSETS, observe_read_candidate(pdf), "7.3")
            self.assertEqual([(row.location, row.text) for row in search.matches], [("page:2", clause)])

    def _run_window(self, directory, reader, source, expected, forbidden, original):
        from tkinter import Tk, filedialog, simpledialog

        label = source.suffix[1:]
        target = directory / (label + "-export.txt")
        profile = ProfilePaths(directory / (label + "-profile"))
        conversation = Memory(profile).create_conversation(datetime.now(timezone.utc))
        root = Tk()
        root.withdraw()
        session = DesktopSession(root, structured_preview=reader, select_structured_export=reader.select)
        states, errors = ["waiting"], []
        search_pdf = source.suffix == ".pdf"
        deadline = perf_counter() + 12
        preview = tuple(f"{location}: {text}" for location, text in expected)

        def poll():
            try:
                self.assertLess(perf_counter(), deadline, f"{label} UI stalled at {states[0]}")
                view = session.view
                if view is not None:
                    body = view.history.get("1.0", "end")
                    if states[0] == "waiting" and not view.selected_file.instate(["disabled"]):
                        states[0] = "read"
                        view.selected_file.invoke()
                    elif states[0] == "read" and all(row in body for row in preview):
                        if forbidden:
                            self.assertNotIn(forbidden, body)
                        self.assertFalse(view.document_export.instate(["disabled"]))
                        states[0] = "export"
                        view.document_export.invoke()
                    elif (states[0] == "export" and target.is_file()
                          and not view.last_output.instate(["disabled"])):
                        contents = target.read_text(encoding="utf-8").splitlines()
                        self.assertEqual(contents[0], "SOURCE SHA256: " + sha256(original).hexdigest())
                        self.assertEqual([json.loads(row) for row in contents[2:]],
                                         [{"location": location, "text": text} for location, text in expected])
                        self.assertEqual(source.read_bytes(), original)
                        states[0] = "reopen"
                        view.last_output.invoke()
                    elif states[0] == "reopen" and "Metin dosyas\u0131 yeniden okunarak do\u011fruland\u0131." in body:
                        if search_pdf:
                            states[0] = "search"
                            self.assertFalse(view.pdf_search.instate(["disabled"]))
                            view.pdf_search.invoke()
                        else:
                            states[0] = "done"
                            session._detach()
                            return
                    elif states[0] == "search" and "1 eşleşen sayfa" in body:
                        self.assertIn("1 taranamayan", body)
                        self.assertNotIn("Old value: 5 cm", body)
                        states[0] = "done"
                        session._detach()
                        return
                root.after(20, poll)
            except Exception as error:
                errors.append(error)
                session._detach()

        with (patch.object(filedialog, "askopenfilename", return_value=str(source)) as pick,
              patch.object(filedialog, "asksaveasfilename", return_value=str(target)) as save,
              patch.object(simpledialog, "askstring", return_value="7.3") as prompt,
              patch("jarvis.__main__.brain_decide") as brain):
            root.after(20, poll)
            code = session.run(lambda desktop: text_session(profile, perf_counter(), hub=None,
                               desktop=desktop, conversation_id=conversation))
            if errors:
                raise errors[0]
            self.assertEqual(code, 0)
            self.assertEqual(states, ["done"])
            pending = [root.tk.call("after", "info", job)[0] for job in root.tk.call("after", "info")]
            self.assertFalse(any(str(script).endswith("_refresh") for script in pending))
            self.assertEqual(pick.call_count, 3 if search_pdf else 2)
            self.assertIn("*.docx", pick.call_args_list[0].kwargs["filetypes"][0][1])
            self.assertEqual(prompt.call_count, 1 if search_pdf else 0)
            save.assert_called_once()
            brain.assert_not_called()
