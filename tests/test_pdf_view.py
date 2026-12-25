import tkinter as tk
import unittest

from jarvis.desktop_session import DesktopSession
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
