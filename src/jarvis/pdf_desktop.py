"""One typed, local PDF desktop operation; results never enter the transcript."""

import asyncio
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Event

from .capability import ArgumentSpec, Capability, EffectKind, Support, ValueKind
from .core import Instruction
from .decision import ActionProposal, Argument
from .pdf_folder import search_pdf_folder
from .pdf_input import PdfInput, open_pdf_input
from .pdf_protocol import PdfCommand
from .pdf_runtime import PdfRuntimeUnavailable, RUNTIME_DIR, budget_for, run_pdf, verified_executable
from .pdf_sandbox import PdfJobTimeout
from .request import ContextReference, Request, RequestSource
from .runtime import EffectState, ResultStatus, RuntimeProblem, WorkerResult


PDF_DOCUMENT = "pc.read_pdf"
PDF_CAPABILITY = Capability(PDF_DOCUMENT, "pc", "pc", "Read one explicitly selected local PDF",
    Support.SUPPORTED, (
        ArgumentSpec("path", ValueKind.TEXT), ArgumentSpec("operation", ValueKind.TEXT),
        ArgumentSpec("first", ValueKind.INTEGER, required=False),
        ArgumentSpec("last", ValueKind.INTEGER, required=False),
        ArgumentSpec("phrase", ValueKind.TEXT, required=False),
        ArgumentSpec("source_identity", ValueKind.TEXT, required=False),
    ), ValueKind.BOOLEAN, EffectKind.READ_ONLY)


@dataclass(frozen=True, slots=True)
class DesktopPdfInput:
    request: Request = field(repr=False)
    path: str = field(repr=False)
    expected: PdfInput | None = field(repr=False)
    command: PdfCommand | None = field(repr=False)
    stop: Event = field(repr=False)
    folder: bool = False


def pdf_proposal(item):
    command = item.command
    operation = "find_folder" if item.folder else "select" if command is None else command.kind
    args = [Argument("path", item.path), Argument("operation", operation)]
    if command is not None:
        if command.first is not None:
            args += [Argument("first", command.first), Argument("last", command.last)]
        if command.phrase is not None:
            args += [Argument("phrase", command.phrase)]
    if item.expected is not None:
        args += [Argument("source_identity", item.expected.file_identity + ":" + item.expected.content_sha256)]
    return ActionProposal(PDF_DOCUMENT, tuple(args))


class PdfDesktopWorker:
    """Request-local Worker whose verified output stays ephemeral in the UI."""
    def __init__(self, item, capacity):
        self._item = item
        self._capacity = capacity
        self._bundle = Path(__file__).with_name(RUNTIME_DIR).absolute()
        self._proposal = pdf_proposal(item)
        self._receipt = None
        self.presentation = None
        self.problem = "PDF kaynağı veya sonucu doğrulanamadı."

    def _execute(self, budget):
        item = self._item
        if item.stop.is_set():
            raise OSError("cancelled")
        if item.folder:
            if item.expected is not None:
                raise ValueError("folder search cannot reuse a single-file selection")
            return search_pdf_folder(self._bundle, item.path, item.command, budget=budget, stop=item.stop)
        if item.command is None and item.expected is None:
            verified_executable(self._bundle)
            with open_pdf_input(item.path, max_bytes=budget.input_bytes) as (source, _):
                return source, None
        if item.command is None or item.expected is None or Path(item.path) != item.expected.path:
            raise OSError("PDF source missing")
        return run_pdf(self._bundle, item.path, item.command, expected=item.expected, budget=budget, stop=item.stop)

    async def run(self, authorization, *, correlation):
        item = self._item
        args = self._proposal.arguments
        failed = WorkerResult(correlation, PDF_DOCUMENT, ResultStatus.FAILED, EffectState.NONE,
                              problem=RuntimeProblem("pdf.unverified"), arguments=args)
        if (authorization.request != item.request or authorization.proposal != self._proposal
                or item.request.source is not RequestSource.UI or item.stop.is_set()):
            return failed
        try:
            budget = budget_for(await self._capacity())
            presentation = await asyncio.to_thread(self._execute, budget)
        except PdfJobTimeout:
            if item.command is not None and item.command.kind == "ocr_find":
                self.problem = "OCR tamamlanamadı. Daha kısa bir fiziksel sayfa aralığı dene."
            return failed
        except PdfRuntimeUnavailable:
            self.problem = ("Korumalı OCR paketi veya yeterli bellek hazır değil."
                            if item.command is not None and item.command.kind == "ocr_find"
                            else "Korumalı PDF okuyucu veya yeterli bellek hazır değil.")
            return failed
        except (OSError, ValueError):
            return failed
        if item.stop.is_set():
            return failed
        evidence = (ContextReference("pdf_observation", correlation.attempt_id + ".pdf"),)
        self.presentation = presentation
        self._receipt = WorkerResult(correlation, PDF_DOCUMENT, ResultStatus.SUCCEEDED, EffectState.NONE,
                                     True, evidence, arguments=args)
        return self._receipt

    def verify(self, authorization, result):
        return (result is self._receipt and self.presentation is not None
                and not self._item.stop.is_set() and authorization.proposal == self._proposal)


def handle_pdf_control(item, *, desktop, worker, scope, received, log, on_working, plans, report):
    """Apply the same Core and Scheduler dispatch without saving a document turn."""
    source = PdfDesktopWorker(item, plans.pdf_ram_available)
    proposal = pdf_proposal(item)
    _, receipt, _ = report(log, Instruction(item.request, proposal), worker.typed_catalog,
        replace(scope, request_id=item.request.request_id), received,
        workers={PDF_DOCUMENT: source}, verifiers={PDF_DOCUMENT: source.verify},
        on_working=on_working, can_apply=lambda: not item.stop.is_set(), plans=plans)
    desktop.pdf_result(item.stop, source.presentation if receipt is not None else None,
                       "PDF işlemi iptal edildi." if item.stop.is_set() else source.problem)
