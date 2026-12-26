import tkinter as tk
import unittest
from pathlib import Path
from threading import Event
from types import SimpleNamespace

from jarvis.desktop_session import DesktopSession
from jarvis.pdf_protocol import PdfPreview
from tkinter import ttk


class PdfViewTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk desktop unavailable: {error}")
        self.addCleanup(self.root.destroy)
        self.session = DesktopSession(self.root)
        frame = ttk.Frame(self.root)
        frame.pack(fill="both", expand=True)
        self.session.view = type("ChatView", (), {"frame": frame})()

    def test_pdf_and_chat_share_the_existing_window(self):
        chat = self.session.view.frame
        self.assertTrue(self.session._open_pdf())
        panel = self.session._pdf_panel
        self.assertIs(panel.window.winfo_toplevel(), self.root)
        self.assertEqual(panel.window.winfo_manager(), "pack")
        self.assertEqual(chat.winfo_manager(), "")
        panel.close()
        self.assertFalse(panel.window.winfo_exists())
        self.assertEqual(chat.winfo_manager(), "pack")
        self.assertTrue(self.session._open_pdf())
        self.assertIsNot(self.session._pdf_panel, panel)

    def test_large_source_preview_scrolls_without_resizing_the_window(self):
        self.assertTrue(self.session._open_pdf())
        panel = self.session._pdf_panel
        self.root.update()
        original_size = self.root.winfo_width(), self.root.winfo_height()
        stop = panel._pending = Event()
        page = PdfPreview(2, 1, 1000, 1000, bytes(3 * 1000 * 1000))
        panel.complete(stop, (SimpleNamespace(path=Path("test.pdf")), page), None)
        self.root.update()
        self.assertEqual((self.root.winfo_width(), self.root.winfo_height()), original_size)
        panel.preview.xview_moveto(1)
        panel.preview.yview_moveto(1)
        self.assertGreater(panel.preview.xview()[0], 0)
        self.assertEqual(panel.preview.xview()[1], 1)
        self.assertGreater(panel.preview.yview()[0], 0)
        self.assertEqual(panel.preview.yview()[1], 1)
        panel.pages.insert("end", "1")
        panel.pages.selection_set(0)
        panel._rows = ((1, "Source text"),)
        panel.show_text()
        self.root.update()
        self.assertIn("Source text", panel.text.get("1.0", "end"))
        self.assertFalse(panel.preview.winfo_ismapped())
        self.assertIsNone(panel._image)
        self.assertEqual(panel.status.cget("text"), "Metin: fiziksel sayfa 1")

    def test_folder_result_uses_file_and_physical_page_for_source(self):
        from unittest.mock import patch
        from jarvis.pdf_folder import PdfFolderResult
        from jarvis.pdf_input import PdfInput

        self.assertTrue(self.session._open_pdf())
        panel = self.session._pdf_panel
        source = PdfInput(Path("C:/local/second.pdf"), "identity", "digest")
        stop = panel._pending = Event()
        panel.complete(stop, PdfFolderResult(source.path.parent, ((source, 7),),
                                             (("broken.pdf", "unread"),), 2, False), None)
        self.assertIn("second.pdf", panel.pages.get(0))
        self.assertIn("7", panel.pages.get(0))
        self.assertIn("broken.pdf", panel.text.get("1.0", "end"))
        with patch.object(panel, "_start") as start:
            panel.pages.selection_set(0)
            panel.render_source()
        self.assertEqual(start.call_args.args[0:2], (str(source.path), source))
        self.assertEqual(start.call_args.args[2].first, 7)

    def test_ocr_uses_selected_range_and_opens_same_bound_source(self):
        from unittest.mock import patch
        from jarvis.pdf_input import PdfInput
        from jarvis.pdf_protocol import PdfCommand, PdfText

        self.assertTrue(self.session._open_pdf())
        panel = self.session._pdf_panel
        source = panel._source = PdfInput(Path("C:/local/scan.pdf"), "identity", "digest")
        for entry, number in ((panel.first, "8"), (panel.last, "9")):
            entry.delete(0, "end")
            entry.insert(0, number)
        panel.phrase.insert(0, "örnek")
        with patch.object(panel, "_start", return_value=True) as start:
            panel.find_ocr()
        command = PdfCommand("ocr_find", 8, 9, "örnek")
        start.assert_called_once_with(str(source.path), source, command)
        stop = panel._pending = Event()
        panel._command = command
        panel.complete(stop, (source, PdfText(99, 9, matches=((9, "örnek"),), unread=(8,))), None)
        self.assertIn("2/2 seçili", panel.status.cget("text"))
        self.assertIn("Okunamayan: 1", panel.status.cget("text"))
        self.assertIn("OCR", panel.text.get("1.0", "end"))
        with patch.object(panel, "_start") as start:
            panel.render_source()
        start.assert_called_once_with(str(source.path), source, PdfCommand("render", 9, 9))
        stop = panel._pending = Event()
        panel.complete(stop, (source, PdfText(99, 9)), None)
        self.assertIn("Taranan sayfalarda eşleşme görülmedi", panel.status.cget("text"))

    def test_search_source_keeps_original_phrase_and_marks_inside_the_view(self):
        from unittest.mock import patch
        from jarvis.pdf_protocol import PdfCommand, PdfText

        self.assertTrue(self.session._open_pdf())
        panel = self.session._pdf_panel
        source = SimpleNamespace(path=Path("test.pdf"))
        stop = panel._pending = Event()
        panel._command = PdfCommand("find", phrase="kır")
        panel.complete(stop, (source, PdfText(2, 2, matches=((2, "KIR"),))), None)
        panel.phrase.insert(0, "different")
        with patch.object(panel, "_start") as start:
            panel.render_source()
        start.assert_called_once_with(str(source.path), source, PdfCommand("render", 2, 2, "kır"))
        stop = panel._pending = Event()
        panel._command = start.call_args.args[2]
        page = PdfPreview(2, 2, 10, 10, bytes(300), ((1, 2, 8, 8),))
        panel.complete(stop, (source, page), None)
        marks = panel.preview.find_withtag("pdf-match")
        self.assertEqual(len(marks), 1)
        self.assertEqual(panel.preview.coords(marks[0]), [1, 2, 8, 8])
        self.assertIn("İlk eşleşme", panel.status.cget("text"))
        panel.show_text()
        self.assertEqual(panel.preview.find_withtag("pdf-match"), ())

    def test_clause_navigation_reuses_the_bound_source_without_another_search(self):
        from unittest.mock import patch
        from jarvis.pdf_protocol import PdfCommand

        self.assertTrue(self.session._open_pdf())
        panel = self.session._pdf_panel
        source = SimpleNamespace(path=Path("test.pdf"))
        stop = panel._pending = Event()
        panel._command = PdfCommand("render", 24, 24, "1600 m")
        panel.complete(stop, (source, PdfPreview(198, 24, 10, 10, bytes(300),
                                                ((1, 1, 4, 4),), (35, 23, 24), 820)), None)
        self.assertIn("Madde 35", panel.status.cget("text"))
        self.assertIn("23–24", panel.status.cget("text"))
        with patch.object(panel, "_start", return_value=True) as start:
            panel.clause_page(-1)
            start.assert_called_once_with(str(source.path), source, PdfCommand("render", 23, 23))
        stop = panel._pending = Event()
        panel._command = start.call_args.args[2]
        self.root.update()
        panel.complete(stop, (source, PdfPreview(198, 23, 900, 1500, bytes(900 * 1500 * 3))), None)
        self.root.update()
        self.assertGreater(panel.preview.yview()[0], 0.50)
        self.assertIn("Madde 35", panel.status.cget("text"))
        self.assertEqual(panel.preview.find_withtag("pdf-match"), ())
        with patch.object(panel, "_start", return_value=True) as start:
            panel.clause_page(-1)
            start.assert_not_called()
        panel.clear_output()
        with patch.object(panel, "_start") as start:
            panel.clause_page(1)
            start.assert_not_called()
