import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import importlib
from pathlib import Path
from threading import Event
import unittest
from unittest.mock import patch

from jarvis.core import Instruction, Receipt, TrustedScope, authorize
from jarvis.pdf_input import PdfInput
from jarvis.pdf_protocol import PdfCommand, PdfText
from jarvis.request import RequestOrigin, RequestSource, UIInput
from jarvis.worker import execute
from jarvis.windows_worker import WindowsWorker


class PdfDesktopTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec("jarvis.pdf_desktop"),
                             "PDF needs an explicitly authorized desktop input")
        self.pdf = importlib.import_module("jarvis.pdf_desktop")
        self.cancel = Event()
        self.source = PdfInput(Path("C:/test/report.pdf"), "identity", "content")
        origin = RequestOrigin("1" * 32, "local", "profile", RequestSource.UI)
        self.request = origin.create("2" * 32, datetime.now(timezone.utc), ui=UIInput(self.pdf.PDF_DOCUMENT))
        self.scope = TrustedScope("profile", "1" * 32, request_id="2" * 32)
        self.item = self.pdf.DesktopPdfInput(self.request, str(self.source.path),
                                             self.source, PdfCommand("find", phrase="test"), self.cancel)

    async def _capacity(self):
        return 3 << 30

    def _execute(self, worker, action):
        available = WindowsWorker.typed_catalog
        verdict = authorize(Instruction(self.request, action), available, self.scope)
        return asyncio.run(execute(verdict, {self.pdf.PDF_DOCUMENT: worker}, self.scope,
                                   verifiers={self.pdf.PDF_DOCUMENT: worker.verify}))

    def test_exact_approved_picker_source_and_opaque_result_receipt(self):
        worker = self.pdf.PdfDesktopWorker(self.item, self._capacity)
        expected = PdfText(4, 4, matches=((2, "test"),))
        with patch.object(self.pdf, "run_pdf", return_value=(self.source, expected)) as run:
            receipt = self._execute(worker, self.pdf.pdf_proposal(self.item))
        self.assertIsInstance(receipt, Receipt)
        self.assertIs(receipt.observed, True)
        self.assertEqual(worker.presentation, (self.source, expected))
        self.assertEqual(run.call_args.args[1:3], (str(self.source.path), self.item.command))
        self.assertIs(run.call_args.kwargs["expected"], self.source)
        self.assertNotIn(self.pdf.PDF_DOCUMENT, {x.capability_id for x in WindowsWorker.catalog.hub.capabilities})

    def test_replaced_approval_or_cancellation_never_runs_pdf_host(self):
        worker = self.pdf.PdfDesktopWorker(self.item, self._capacity)
        with patch.object(self.pdf, "run_pdf") as run:
            different = replace(self.item, path="C:/test/other.pdf")
            self.assertNotIsInstance(self._execute(worker, self.pdf.pdf_proposal(different)), Receipt)
            self.cancel.set()
            self.assertNotIsInstance(self._execute(worker, self.pdf.pdf_proposal(self.item)), Receipt)
        run.assert_not_called()
        self.assertIsNone(worker.presentation)

    def test_folder_search_uses_the_exact_folder_and_existing_authority(self):
        command = PdfCommand("find", phrase="test")
        item = replace(self.item, path=str(self.source.path.parent), expected=None, command=command, folder=True)
        worker = self.pdf.PdfDesktopWorker(item, self._capacity)
        with patch.object(self.pdf, "search_pdf_folder", return_value=object()) as search:
            other = replace(item, path="C:/other")
            self.assertNotIsInstance(self._execute(worker, self.pdf.pdf_proposal(other)), Receipt)
            proposal = self.pdf.pdf_proposal(item)
            self.assertIn(("operation", "find_folder"), [(a.name, a.value) for a in proposal.arguments])
            self.assertIsInstance(self._execute(worker, proposal), Receipt)
        self.assertEqual(search.call_args.args[1:3], (item.path, command))
