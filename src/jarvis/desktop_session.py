"""Tk input and presentation for the existing JARVIS session."""

from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from queue import Queue, SimpleQueue
from threading import Event, Lock, RLock, Thread
from uuid import uuid4

from .conversation_view import Activity, Control, ConversationView, Message, Snapshot, Speaker, choose_new_text_path
from .file_changes import (FOLDER_PREVIEW_MAX_ENTRIES, FolderContentSearch, FolderIdentity, ListedFile, PdfMatch, SelectedFileMove,
                           select_folder_preview, select_folder_search,
                           select_relocation_source)
from .file_documents import (FileObservationError, LocalStructuredPreview, SelectedFile, SelectedPdfSearch, SelectedSummaryPreview,
                             select_text_preview)
from .file_changes import ContentIdentity
from .document_discovery import select_pdf_passage_search
from .document_conversion import (OFFICE_PDF_SUFFIXES, DocumentExportSelection, SelectedImagePdf,
                                  SelectedOfficePdf, SelectedPdfDocx, SelectedPdfPng, SelectedPdfTableXlsx, SelectedWorkbookCsv, bind_export_destination,
                                  export_suffix, select_image_pdf, select_office_pdf, select_pdf_docx, select_pdf_png,
                                  select_pdf_table_xlsx, select_workbook_csv)
from .document_report import (CsvOperation, CsvReportInput, CsvReportSave, SavedCsvReport, select_csv_report,
                              select_csv_report_destination, select_revision_comparison, select_workbook_comparison, select_workbook_search,
                              SelectedWorkbookSearch, WorkbookReportInput)
from .request import Request, RequestSource, UIInput
from .datapolicy import contains_secret
from .windows_device import Window
from .windows_worker import (FOREGROUND_FORM, FOREGROUND_SELECT, MENU_EXPAND, OPEN_SAVED_NOTEPAD, READ_CALCULATOR_RESULT,
                             MOVE_SELECTED_FILE, QUARANTINE_SELECTED_FILE, READ_CSV_REPORT, READ_FOLDER_INVENTORY, READ_SELECTED_TEXT,
                             RENAME_SELECTED_FILE, RESTORE_SELECTED_MOVE, SAVE_CSV_REPORT, SAVE_DOCUMENT_EXPORT, SAVE_NEW_TEXT,
                             SEARCH_FOLDER_CONTENT, WATCH_SELECTED_FOLDER, WINDOW_ACTIVATE, SavedTextPreview)
from .voice_input import VoiceInputError, capture, open_microphone
from .workbook_conversion import csv_workbook_available


FIND_VISIBLE_TEXT = "pc.find_visible_text"


@dataclass(frozen=True)
class DesktopWindowReturn:
    request: Request
    source_window: int


@dataclass(frozen=True)
class DesktopNewText:
    request: Request
    path: str = field(repr=False)
    text: str = field(repr=False)


@dataclass(frozen=True)
class DesktopSavedNotepad:
    request: Request
    path: str = field(repr=False)
    text: str = field(repr=False)
    saved_identity: str = field(repr=False)
    verify_stop: Event | None = field(default=None, repr=False)


@dataclass(frozen=True)
class DesktopCalculatorRead:
    request: Request


@dataclass(frozen=True)
class DesktopDocumentDraft:
    request: Request
    text: str = field(repr=False)
    english_passages: bool = False


@dataclass(frozen=True)
class DesktopDocumentRead:
    request: Request
    selection: (SelectedFile | FolderIdentity | ListedFile | SavedTextPreview | CsvReportInput
                | FolderContentSearch | SavedCsvReport | ContentIdentity | SelectedPdfSearch | SelectedSummaryPreview | SelectedWorkbookSearch) = field(repr=False)


@dataclass(frozen=True)
class DesktopFileMove:
    request: Request
    selection: SelectedFileMove = field(repr=False)


@dataclass(frozen=True)
class DesktopCsvSave:
    request: Request
    binding: CsvReportSave = field(repr=False)
    ticket: object = field(repr=False)


@dataclass(frozen=True)
class DesktopDocumentExport:
    request: Request
    binding: DocumentExportSelection = field(repr=False)
    ticket: object = field(repr=False)


@dataclass(frozen=True)
class DesktopAttachedText:
    request: Request
    selection: SelectedFile = field(repr=False)


@dataclass(frozen=True)
class DesktopTargetControl:
    request: Request
    source_window: int
    stop: Event = field(repr=False)
    labels: tuple[str, ...] = field(default=(), repr=False)
    texts: tuple[str, ...] = field(default=(), repr=False)
    target: Window | None = None
    binding: str = field(default="", repr=False)


class DesktopSession:
    def __init__(self, root, *, structured_preview: LocalStructuredPreview | None = None,
                 workbook_report_decoder=None, experimental_exports=False, experimental_pdf_png=False,
                 experimental_image_pdf=False, office_pdf_converters=None, pdf_table_converter=None, pdf_docx_converter=None,
                 folder_pdf_search=None, folder_pdf_lines=None):
        self.root = root
        self._structured_preview = structured_preview
        self._folder_pdf_search = folder_pdf_search
        self._folder_pdf_lines = folder_pdf_lines
        self._experimental_exports = experimental_exports is True
        self._document_export_enabled = self._experimental_exports or csv_workbook_available()
        self._workbook_report_decoder = workbook_report_decoder
        self._experimental_pdf_png = experimental_pdf_png and experimental_exports
        self._experimental_image_pdf = experimental_image_pdf and experimental_exports
        self._pdf_docx_converter = (pdf_docx_converter if self._experimental_exports
                                    and callable(pdf_docx_converter) else None)
        self._pdf_table_converter = (pdf_table_converter if self._experimental_exports
                                     and callable(pdf_table_converter) else None)
        self._office_pdf_converters = {}
        if self._experimental_exports and isinstance(office_pdf_converters, dict):
            self._office_pdf_converters = {suffix: office_pdf_converters[suffix] for suffix in OFFICE_PDF_SUFFIXES
                                           if callable(office_pdf_converters.get(suffix))}
        self._requests = Queue()
        self._events = SimpleQueue()
        self._after_render = deque()
        self._refresh_timer = None
        self._messages = deque(maxlen=40)
        self._audio_lock = RLock()
        self._closed = Event()
        self._confirmation_lock = Lock()
        self._confirmation = None
        self._capture_stop = self._capture_ready = self._capture_thread = None
        self._pdf_scan_stop = None
        self._capture_priority = None
        self._busy = False
        self._status = ""
        self._working = False
        self._audio_busy = False
        self._revision = 0
        self._previous = None
        self._saved_text = None
        self._last_saved_output = None
        self._csv_preview = None
        self._rename_selection = None
        self._move_pick = (None, None)
        self._last_move = None
        self._saved_open_requested = False
        self._document_ticket = None
        self._folder_ticket = None
        self._folder_entries = ()
        self._pending_file_attachment = None
        self._target_stop = self._target_choice = None
        self._chat_target_request = None
        self._voice_origin = self._text_origin = None
        self._microphone = self._output = None
        self.view = None
        self.exit_code = 1

    def configure(self, text_origin, voice_origin, output, voice_model_dir, microphone, history,
                  capture_priority=None):
        self._capture_priority = capture_priority
        mic = None
        if voice_model_dir is not None:
            try:
                mic = open_microphone(voice_model_dir, microphone)
            except VoiceInputError:
                self.notice("Mikrofon kullanılamıyor. Yazılı giriş açık.")
        self._events.put(("ready", (text_origin, voice_origin, output, mic, tuple(history))))

    def requests(self):
        while not self._closed.is_set():
            request = self._requests.get()
            if request is None or self._closed.is_set():
                return
            yield request

    def reply(self, response, spoken):
        self._events.put(("reply", response))
        with self._audio_lock:
            if spoken is not None and self._output is not None and not self._closed.is_set():
                self._output.speak(spoken)

    def set_muted(self, value):
        with self._audio_lock:
            if self._output is not None:
                self._output.set_muted(value)

    def result(self, text):
        # Background completion never releases a foreground request.
        self._events.put(("result", text))

    def after_render(self, callback):
        self._events.put(("after_render", callback))

    def notice(self, text):
        self._events.put(("notice", text))

    def request_status(self, text):
        self._events.put(("request_status", text))

    def working(self, value):
        self._events.put(("working", value))

    def _submit(self, text):
        if self._closed.is_set() or self._busy or self._capture_stop is not None:
            return False
        request = self._text_origin.create(uuid4().hex, datetime.now(timezone.utc), text=text)
        self._cancel_target()
        self._messages.append(Message(Speaker.USER, text))
        self._chat_target_request = request.request_id
        self._status = ""
        self._busy = True
        attached = self._pending_file_attachment
        self._clear_text_attachment()
        self._requests.put(request if attached is None else DesktopAttachedText(request, attached))
        return True

    def _attach_text_file(self, path):
        if not path or self._closed.is_set() or self._busy or self._capture_stop is not None:
            return False
        self._clear_text_attachment()
        try:
            selected = select_text_preview(path)
        except FileObservationError:
            self.notice("Eklenecek metin dosyası doğrulanamadı.")
            return False
        self._pending_file_attachment = selected
        if self.view is not None:
            self.view.offer_text_attachment(True)
        return True

    def _clear_text_attachment(self):
        if self._pending_file_attachment is not None:
            self._pending_file_attachment = None
            if self.view is not None:
                self.view.offer_text_attachment(False)

    def _submit_control(self, capability, build_input):
        if self._closed.is_set() or self._busy or self._capture_stop is not None:
            return False
        origin = replace(self._text_origin, source=RequestSource.UI)
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), ui=UIInput(capability))
        item = build_input(request)
        self._chat_target_request = None
        self._status = ""
        self._busy = True
        self._requests.put(item)
        return True

    def _return_to_notepad(self):
        return self._submit_control(WINDOW_ACTIVATE, lambda request: DesktopWindowReturn(
            request, int(self.root.wm_frame(), 0)))

    def _read_calculator_result(self):
        return self._submit_control(READ_CALCULATOR_RESULT, DesktopCalculatorRead)

    def calculator_result(self, result):
        self._events.put(("calculator_result", result))

    def _select_rename_file(self, path):
        self._rename_selection = None
        if not path or self._busy or not self.local_effect_allowed():
            return None
        try:
            self._rename_selection = select_relocation_source(path)
        except FileObservationError:
            self.notice("Yeniden adlandırılacak belge doğrulanamadı.")
        return self._rename_selection

    def _submit_selected_rename(self, selected, name):
        current, self._rename_selection = self._rename_selection, None
        if current is None or current is not selected or not name or not self.local_effect_allowed():
            return False
        try:
            selection = SelectedFileMove(selected, select_folder_preview(selected.path.parent), name=name)
        except FileObservationError:
            self.notice("Aynı klasörde, uzantıyı koruyan farklı bir dosya adı gir.")
            return False
        return self._submit_control(RENAME_SELECTED_FILE, lambda request: DesktopFileMove(request, selection))

    def _select_relocation_file(self, path):
        self._move_pick = (None, None)
        self._consume("verified_move", None)
        if not path or self._busy or not self.local_effect_allowed():
            return None
        try:
            source = select_relocation_source(path)
        except (OSError, ValueError):
            self.notice("Taşınacak belge doğrulanamadı.")
            return None
        self._move_pick = (source, None)
        return source

    def _select_move_destination(self, source, path):
        if source is None or source is not self._move_pick[0] or not path or not self.local_effect_allowed():
            return None
        try:
            folder = select_folder_preview(path)
            if folder.path == source.path.parent or folder.device != source.device:
                raise FileObservationError("unsupported_move_destination")
        except (OSError, ValueError):
            self.notice("Aynı diskte farklı, yerel bir klasör seç.")
            return None
        self._move_pick = (source, folder)
        return folder

    def _submit_selected_move(self, source, folder):
        return self._submit_selected_relocation(MOVE_SELECTED_FILE, source, folder)

    def _submit_selected_quarantine(self, source, folder):
        return self._submit_selected_relocation(QUARANTINE_SELECTED_FILE, source, folder)

    def _submit_selected_relocation(self, operation, source, folder):
        current, self._move_pick = self._move_pick, (None, None)
        if (source is None or folder is None or source is not current[0] or folder is not current[1]
                or not self.local_effect_allowed()):
            return False
        selection = SelectedFileMove(source, folder)
        return self._submit_control(operation, lambda request: DesktopFileMove(request, selection))

    def file_move_result(self, proof):
        self._events.put(("verified_move", proof))

    def _undo_selected_move(self):
        proof = self._last_move
        if proof is None:
            return False
        selection = SelectedFileMove(proof.output.selection, proof.change.source_folder, proof)
        if not self._submit_control(RESTORE_SELECTED_MOVE, lambda request: DesktopFileMove(request, selection)):
            return False
        self._consume("verified_move", None)
        return True

    def _submit_selected_file(self, path):
        reader = self._structured_preview
        observe = reader.select if path and reader is not None and reader.supports(path) else select_text_preview
        return self._submit_document_read(path, READ_SELECTED_TEXT, observe)

    @staticmethod
    def _pdf_text_range_available(reader):
        return any(callable(getattr(reader, name, None)) for name in ("pdf_range_read", "pdf_folder_index"))

    def _submit_pdf_text_range(self, path, first, last):
        reader = self._structured_preview
        if self._pdf_text_range_available(reader) is False:
            return False
        return self._submit_document_read(path, READ_SELECTED_TEXT,
                                          lambda chosen: reader.select_pdf_range(chosen, first, last))

    def _complete_pdf_lines(self):
        return self._folder_pdf_lines or getattr(self._structured_preview, "pdf_folder_index", None)

    def _submit_document_summary(self, path, *, focus="", whole_pdf=False, scan_pdf=False):
        reader = self._structured_preview
        if type(focus) is not str or len(focus) > 500 or (focus and not focus.isprintable()):
            self.notice("Özet konusunu en fazla 500 karakter ve tek satır olarak yaz.")
            return False
        if (not path or reader is None or not reader.supports(path)
                or Path(path).suffix.casefold() not in (".pdf", ".docx")):
            return False
        if scan_pdf:
            if not focus.strip() or len(focus.strip()) > 160 or reader.pdf_summary_ocr is None:
                self.notice("OCR i\u00e7in en fazla 160 karakterlik bir odak ve OCR okuyucusu gerekli.")
                return False
            return self._submit_pdf_scan(path, lambda chosen, stop, progress: SelectedSummaryPreview(
                reader.select_summary(chosen, ocr_focus=focus, cancelled=stop, progress=progress), focus.strip()))
        if whole_pdf and self._folder_pdf_lines is not None:
            reader = replace(reader, pdf_folder_index=self._complete_pdf_lines())
        return self._submit_document_read(path, READ_SELECTED_TEXT,
                                          lambda chosen: SelectedSummaryPreview(
                                              reader.select_summary(chosen, whole_pdf=whole_pdf), focus.strip()))

    def _submit_revision_comparison(self, old, new, focus):
        reader = self._structured_preview
        if reader is not None and self._folder_pdf_search is not None:
            reader = replace(reader, pdf_folder_search=self._folder_pdf_search,
                             pdf_folder_index=self._complete_pdf_lines())
        return self._submit_document_read((old, new), READ_SELECTED_TEXT,
                                          lambda paths: select_revision_comparison(paths, focus, reader=reader))

    def _submit_pdf_search(self, path, query):
        reader = self._structured_preview
        if reader is None or reader.pdf_search is None or not path or Path(path).suffix.casefold() != ".pdf":
            return False
        return self._submit_document_read(path, READ_SELECTED_TEXT, lambda chosen: reader.select_pdf(chosen, query))

    def _submit_pdf_passages(self, path, phrases, *, required=()):
        read_pages = self._complete_pdf_lines()
        if not callable(read_pages):
            return False
        return self._submit_document_read(path, READ_SELECTED_TEXT, lambda chosen: select_pdf_passage_search(
            chosen, phrases, required=required, read_pages=read_pages))

    def _submit_pdf_full_search(self, path, query, *, use_index=False):
        reader = self._structured_preview
        if (self._pdf_scan_stop is not None or reader is None or reader.pdf_full_search is None
                or not path or Path(path).suffix.casefold() != ".pdf"):
            return False
        return self._submit_pdf_scan(path, lambda chosen, stop, progress:
                                     reader.select_pdf_full(chosen, query, stop, progress, use_index=use_index))

    def _submit_pdf_scan(self, path, select):
        if self._pdf_scan_stop is not None:
            return False
        stop = Event()

        def progress(done, total):
            self._events.put(("pdf_scan_progress", (stop, done, total)))

        started = self._submit_document_read(
            path, READ_SELECTED_TEXT,
            lambda chosen: select(chosen, stop.is_set, progress))
        if started:
            self._pdf_scan_stop = stop
            self._status = "Tam tarama hazırlanıyor."
            self.view.pdf_full_stop.state(["!disabled"])
        return started

    def _finish_pdf_scan(self):
        if self._pdf_scan_stop is not None:
            self._pdf_scan_stop = None
            if self.view is not None and self.view.pdf_full_stop is not None:
                self.view.pdf_full_stop.state(["disabled"])

    def _stop_pdf_full_search(self):
        if self._pdf_scan_stop is not None:
            self._pdf_scan_stop.set()
            self._status = "Tarama durduruluyor; mevcut sayfa tamamlanıyor."
            self.view.pdf_full_stop.state(["disabled"])

    def _submit_selected_folder(self, path):
        if not path or self._closed.is_set() or self._busy or self._capture_stop is not None:
            return False
        self._show_inventory_files(())
        return self._submit_document_read(path, READ_FOLDER_INVENTORY, select_folder_preview)

    def _submit_folder_search(self, path, query, *, suffix=None, modified_from=None, modified_to=None,
                              alternative_phrases=(), index_mode=None, required_phrase=""):
        def select(chosen):
            if (self._folder_pdf_search is not None and index_mode == "use"
                    and (suffix == ".pdf" or isinstance(suffix, tuple) and ".pdf" in suffix)):
                raise FileObservationError("folder_pdf_index_unavailable")
            return select_folder_search(chosen, query, suffix=suffix,
                                        modified_from=modified_from, modified_to=modified_to,
                                        pdf_search=self._folder_pdf_search or
                                        getattr(self._structured_preview, "pdf_folder_search", None),
                                        alternative_phrases=alternative_phrases, required_phrase=required_phrase,
                                        word_reader=self._structured_preview, index_mode=index_mode,
                                        pdf_index_read=self._folder_pdf_lines or
                                        getattr(self._structured_preview, "pdf_folder_index", None))

        if not self._submit_document_read(path, SEARCH_FOLDER_CONTENT, select):
            return False
        self._show_inventory_files(())
        return True

    def folder_search_result(self, text, *, entries=()):
        self._events.put(("folder_search_result", (text, entries)))

    def _submit_folder_watch(self, path):
        return self._submit_document_read(path, WATCH_SELECTED_FOLDER, select_folder_preview)

    def folder_watch_result(self, text):
        self._events.put(("folder_watch_result", text))

    def _show_inventory_files(self, entries):
        self._folder_ticket = ticket = object() if entries else None
        self._folder_entries = entries
        if self.view is not None:
            self.view.offer_inventory_files(tuple(entry.inventory_label for entry in entries),
                                            tuple(entry.preview_available for entry in entries),
                                            lambda index: self._submit_inventory_row(ticket, index))

    def _submit_inventory_row(self, ticket, index):
        if (ticket is None or self._folder_ticket is not ticket or type(index) is not int
                or not 0 <= index < len(self._folder_entries)):
            return False
        selection = self._folder_entries[index]
        if not selection.preview_available:
            return False
        if isinstance(selection.match, PdfMatch):
            reader = self._structured_preview
            page_read = getattr(reader, "pdf_page_read", None)
            if self._folder_pdf_search is not None:
                def page_read(data, page):
                    return reader.pdf_range_read(data, page, page)[0]
            selection = replace(selection,
                                pdf_page_read=page_read,
                                pdf_page_index=getattr(self._structured_preview, "pdf_folder_index", None))
        return self._submit_control(READ_SELECTED_TEXT, lambda request: DesktopDocumentRead(request, selection))

    def _submit_document_read(self, path, operation, observe):
        if not path or self._closed.is_set() or self._busy or self._capture_stop is not None:
            return False
        try:
            selection = observe(path)
        except FileObservationError as exc:
            if operation == READ_SELECTED_TEXT and exc.args == ("unsupported_preview_format",):
                self.notice("Bu dosya türü okunmadı. Yerel önizleme için TXT, MD veya CSV seç.")
            else:
                self.notice("Seçilen hedef doğrulanamadı veya desteklenmiyor.")
            return False
        return self._submit_control(operation, lambda request: DesktopDocumentRead(request, selection))

    def _submit_csv_report(self, paths, group_column, amount_column):
        return self._submit_csv_analysis(paths, group_column, amount_column, operation=CsvOperation.GROUP)

    def _submit_csv_comparison(self, paths, key_column, value_column):
        return self._submit_csv_analysis(paths, key_column, value_column, operation=CsvOperation.COMPARE)

    def _submit_workbook_draft(self, text):
        if (self._workbook_report_decoder is None or type(text) is not str
                or not 1 <= len(text.strip()) <= 500 or not text.isprintable() or contains_secret(text)):
            return False
        return self._submit_control("document.workbook_filter_draft",
                                    lambda request: DesktopDocumentDraft(request, text.strip()))

    def _submit_text_query_draft(self, text, *, english_passages=False):
        reader = self._structured_preview
        if (not (callable(getattr(reader, "pdf_folder_search", None))
                 or (reader is not None and reader.supports("document.docx"))) or type(text) is not str
                or not 1 <= len(text.strip()) <= 500 or not text.isprintable() or contains_secret(text)):
            return False
        return self._submit_control("document.text_query_draft",
                                    lambda request: DesktopDocumentDraft(request, text.strip(), english_passages))

    def text_query_draft_result(self, draft):
        self._events.put(("text_query_draft_result", draft))

    def workbook_draft_result(self, draft):
        self._events.put(("workbook_draft_result", draft))

    def _submit_workbook_search(self, paths, query, *, row_filter=None, index_mode=None):
        if self._workbook_report_decoder is None:
            return False
        return self._submit_document_read(paths, READ_SELECTED_TEXT, lambda chosen: select_workbook_search(
            chosen, query, decode=self._workbook_report_decoder, row_filter=row_filter, index_mode=index_mode))

    def _submit_workbook_comparison(self, paths, sheet, key_column, value_column):
        decode = self._workbook_report_decoder
        if decode is None:
            return False
        return self._submit_report_analysis(paths, lambda items: select_workbook_comparison(
            items, sheet, key_column, value_column, decode=decode))

    def _submit_csv_combine(self, paths):
        return self._submit_csv_analysis(paths, "", "", operation=CsvOperation.COMBINE)

    def _clear_csv_preview(self):
        self._csv_preview = None
        if self.view is not None:
            self.view.offer_csv_save(False)

    def _submit_csv_analysis(self, paths, first, second, *, operation):
        return self._submit_report_analysis(paths, lambda items: select_csv_report(items, first, second,
                                                                                    operation=operation))

    def _submit_report_analysis(self, paths, observe):
        if not paths or self._closed.is_set() or self._busy or self._capture_stop is not None:
            return False
        self._clear_csv_preview()
        return self._submit_document_read(paths, READ_CSV_REPORT, observe)

    def _observe_document_export(self, path, *, sheet=None, png_page=None, office_pdf=False, pdf_table=None, pdf_docx=False):
        if not path or not self._document_export_enabled or not self.local_effect_allowed():
            return None
        try:
            reader = self._structured_preview
            if pdf_docx:
                if (pdf_docx is not True or office_pdf or sheet is not None or png_page is not None
                        or pdf_table is not None or self._pdf_docx_converter is None):
                    return None
                source = select_pdf_docx(path, convert=self._pdf_docx_converter)
            elif pdf_table is not None:
                if (office_pdf or sheet is not None or png_page is not None or self._pdf_table_converter is None
                        or type(pdf_table) is not tuple or len(pdf_table) != 2):
                    return None
                source = select_pdf_table_xlsx(path, *pdf_table, convert=self._pdf_table_converter)
            elif office_pdf:
                convert = self._office_pdf_converters.get(Path(path).suffix.casefold())
                if office_pdf is not True or sheet is not None or png_page is not None or convert is None:
                    return None
                source = select_office_pdf(path, convert=convert)
            elif png_page is not None:
                render = getattr(reader, "pdf_raster", None)
                if sheet is not None or not self._experimental_pdf_png or not callable(render):
                    return None
                source = select_pdf_png(path, png_page, render=render)
            elif sheet is not None:
                if not self._experimental_exports or self._workbook_report_decoder is None:
                    return None
                source = select_workbook_csv(path, sheet, decode=self._workbook_report_decoder)
            elif self._experimental_image_pdf and Path(path).suffix.casefold() in (".png", ".jpg", ".jpeg"):
                convert = getattr(reader, "image_pdf", None)
                if not callable(convert):
                    return None
                source = select_image_pdf(path, convert=convert)
            elif Path(path).suffix.casefold() == ".csv":
                source = select_text_preview(path)
            elif self._experimental_exports and reader is not None and reader.supports(path):
                source = reader.select(path)
            else:
                raise FileObservationError("unsupported_document_export")
            return source, export_suffix(source)
        except FileObservationError:
            self.notice("Dönüştürülecek belge doğrulanamadı.")
            return None

    def _submit_document_export(self, source, path):
        if not path or not self._document_export_enabled or not self.local_effect_allowed():
            return False
        if isinstance(source, (str, Path)):
            selection = self._observe_document_export(source)
            if selection is None:
                return False
            source, _ = selection
        if not self._experimental_exports and (not isinstance(source, SelectedFile)
                                               or source.path.suffix.casefold() != ".csv"):
            return False
        if isinstance(source, SelectedWorkbookCsv) and source.decode is not self._workbook_report_decoder:
            return False
        if isinstance(source, SelectedImagePdf) and (not self._experimental_image_pdf
                or source.convert is not getattr(self._structured_preview, "image_pdf", None)):
            return False
        if (isinstance(source, SelectedOfficePdf) and source.convert is not
                self._office_pdf_converters.get(source.source.path.suffix.casefold())):
            return False
        if isinstance(source, SelectedPdfDocx) and source.convert is not self._pdf_docx_converter:
            return False
        if isinstance(source, SelectedPdfTableXlsx) and source.convert is not self._pdf_table_converter:
            return False
        if isinstance(source, SelectedPdfPng) and (not self._experimental_pdf_png
                or source.render is not getattr(self._structured_preview, "pdf_raster", None)):
            return False
        try:
            binding = bind_export_destination(source, path)
        except FileObservationError:
            self.notice("Dönüşüm hedefi doğrulanamadı.")
            return False
        return self._submit_control(SAVE_DOCUMENT_EXPORT, lambda request: DesktopDocumentExport(
            request, binding, self.track_document_transfer()))

    def _submit_csv_save(self, path):
        if not path or self._csv_preview is None or not self.local_effect_allowed():
            return False
        try:
            binding = select_csv_report_destination(path, self._csv_preview)
        except FileObservationError:
            self.notice("Raporun hedefi doğrulanamadı.")
            return False
        if self._submit_control(SAVE_CSV_REPORT, lambda request: DesktopCsvSave(
                request, binding, self.track_document_transfer())):
            self._clear_csv_preview()
            return True
        return False

    def csv_report_result(self, text, *, preview=None):
        self._events.put(("csv_report_result", (text, preview)))

    def document_summary_result(self, text):
        self._events.put(("document_summary_result", text))

    def selected_file_result(self, text):
        self._events.put(("selected_file_result", text))

    def selected_folder_result(self, text, *, entries=()):
        self._events.put(("selected_folder_result", (text, entries)))

    def _save_new_text(self, path, text):
        if not path or not text.strip() or len(text) > 512 or not text.isprintable():
            return False
        if not self._submit_control(SAVE_NEW_TEXT, lambda request: DesktopNewText(request, path, text)):
            return False
        self._offer_saved_text(None)
        return True

    def track_document_transfer(self):
        with self._confirmation_lock:
            self._document_ticket = ticket = object()
            self._saved_text = None
            self._saved_open_requested = False
            self._events.put(("clear_saved_text", ticket))
            return ticket

    def _preview_last_output(self):
        with self._confirmation_lock:
            if self._last_saved_output is None:
                return False
            selection = self._last_saved_output
            return self._submit_control(READ_SELECTED_TEXT, lambda request: DesktopDocumentRead(request, selection))

    def verified_output(self, path, text, identity, *, ticket):
        self._events.put(("verified_output", (SavedTextPreview(path, text, identity), ticket)))

    def verified_document_export(self, saved, *, ticket):
        self._events.put(("verified_output", (saved, ticket)))

    def verified_report_output(self, saved, *, ticket):
        self._events.put(("verified_output", (saved, ticket)))

    def saved_text(self, path, text, identity, *, verify_only=False, ticket=None):
        self._events.put(("saved_text", ((path, text, identity), verify_only, ticket)))

    def _offer_saved_text(self, saved, *, verify_only=False, ticket=None):
        with self._confirmation_lock:
            if verify_only and (ticket is None or self._document_ticket is not ticket):
                return
            self._document_ticket = None
            self._saved_text = saved
            self._saved_open_requested = verify_only
            if saved is not None and not verify_only:
                self._last_saved_output = SavedTextPreview(*saved)
        if self.view is not None:
            self.view.offer_saved_text(saved is not None, verify_only=verify_only)
            self.view.offer_last_output(self._last_saved_output is not None)
        if verify_only:
            self._status = "Dosya kaydedildi. A\u00e7\u0131k sekmeyi dosyay\u0131 yeniden a\u00e7madan do\u011frulayabilirsin."

    def _open_saved_notepad(self):
        with self._confirmation_lock:
            if self._saved_text is None:
                return False
            path, text, identity = self._saved_text
            recheck = self._saved_open_requested
            if not self._submit_control(OPEN_SAVED_NOTEPAD, lambda request: DesktopSavedNotepad(
                    request, path, text, identity, self._closed if recheck else None)):
                return False
            self._saved_open_requested = True
        if not recheck and self.view is not None:
            self.view.offer_saved_text(True, verify_only=True)
        return True

    def offer_chat_target(self, request_id, operation, label, texts):
        self._events.put(("chat_target", (request_id, operation, label, texts)))

    def _inspect_target(self, operation, label, texts=()):
        if operation not in (FOREGROUND_SELECT, MENU_EXPAND, FOREGROUND_FORM, FIND_VISIBLE_TEXT):
            return False
        form = operation == FOREGROUND_FORM
        labels = label if form else (label,)
        if (type(labels) is not tuple or len(labels) != (2 if form else 1)
                or any(type(name) is not str or not name.strip() or len(name) > 256 or not name.isprintable()
                       for name in labels)
                or type(texts) is not tuple or len(texts) != (2 if form else 0)
                or any(type(value) is not str or not 1 <= len(value) <= 512 or not value.isprintable() for value in texts)
                or form and labels[0] == labels[1]
                or operation == FIND_VISIBLE_TEXT and (len(labels[0]) > 160 or contains_secret(labels[0]))):
            return False
        stop = Event()
        source = int(self.root.wm_frame(), 0)
        if not self._submit_control(operation, lambda request:
                                    DesktopTargetControl(request, source, stop, labels=labels, texts=texts)):
            return False
        self._cancel_target()
        self._target_stop = stop
        self.view.offer_target("", cancellable=True)
        self._status = ("8 saniye içinde arama sonuçlarının bulunduğu Dosya Gezgini penceresine geç."
                        if operation == FOREGROUND_SELECT else
                        "8 saniye içinde menünün bulunduğu pencereye geç." if operation == MENU_EXPAND else
                        "8 saniye içinde okunacak pencereye geç." if operation == FIND_VISIBLE_TEXT else
                        "8 saniye içinde formun bulunduğu pencereye geç.")
        return True

    def _confirm_target(self):
        if self._target_choice is None or self._target_stop is None:
            return False
        operation, target, binding, texts = self._target_choice
        stop = self._target_stop
        source = int(self.root.wm_frame(), 0)
        if not self._submit_control(operation, lambda request:
                                    DesktopTargetControl(request, source, stop, texts=texts, target=target, binding=binding)):
            return False
        self._target_choice = None
        self.view.offer_target("", cancellable=True)
        self._status = "8 saniye içinde aynı hedef pencereye dön."
        return True

    def _cancel_target(self):
        if self._target_stop is not None:
            self._target_stop.set()
            self._target_stop = self._target_choice = None
            if self.view is not None:
                self.view.offer_target("", cancellable=False)
            self._status = "Masaüstü işlemi iptal edildi."

    def target_observed(self, stop, choice=None, preview=""):
        self._events.put(("target_observed", (stop, choice, preview)))

    def target_finished(self, stop):
        self._events.put(("target_finished", stop))

    def local_effect_allowed(self):
        return not self._closed.is_set()

    def _capture(self, stop, ready):
        rec, sd, device = self._microphone
        event = ("final", None)
        try:
            with self._audio_lock:
                if self._output is not None and not self._output.stop():
                    raise VoiceInputError("Önceki ses akışı kapanmadı.")
            if not self._closed.is_set() and not stop.is_set():
                final, _ = capture(rec, sd, device, stop, ready=ready, origin=self._voice_origin)
                event = ("final", final)
        except (OSError, ValueError, RuntimeError, sd.PortAudioError):
            event = ("mic_error", None)
        finally:
            # capture() owns the stream context; close/stop only requests exit.
            if self._capture_priority is not None:
                self._capture_priority(False)
        self._events.put(event)

    def _control(self, control):
        if self._closed.is_set() or not isinstance(control, Control):
            return
        if control is Control.BEGIN_CAPTURE:
            if self._microphone is None or self._busy or self._capture_stop is not None:
                return
            self._cancel_target()
            self._capture_stop, self._capture_ready = Event(), Event()
            self._capture_thread = Thread(target=self._capture, daemon=True,
                                          args=(self._capture_stop, self._capture_ready))
            if self._capture_priority is not None:
                self._capture_priority(True)
            try:
                self._capture_thread.start()
            except RuntimeError:
                self._capture_thread = None
                if self._capture_priority is not None:
                    self._capture_priority(False)
                self._events.put(("mic_error", None))
        elif control is Control.END_CAPTURE:
            if self._capture_stop is not None:
                self._capture_stop.set()
        elif control is Control.STOP_SPEECH:
            if self._output is not None:
                self._output.interrupt_current()
        elif self._output is not None and not self._audio_busy:
            self._audio_busy = True

            def audio_control():
                try:
                    self.set_muted(control is Control.MUTE)
                finally:
                    self._events.put(("audio_done", None))

            Thread(target=audio_control, daemon=True).start()

    def confirm_plan_volume(self, level):
        message = f"Bu planda Windows sesini %{level} yapmaya izin veriyor musun?"
        return self._request_confirmation("confirm_effect", message) is True

    def confirm_youtube_effect(self, url, operation, *, query=None):
        labels = {
            "open": "Video sayfasını aç", "play": "Oynat", "pause": "Duraklat",
            "forward": "5 saniye ileri sar", "search": "YouTube’da ara",
        }
        label = labels.get(operation)
        if label is None or (operation == "search") != (query is not None):
            return False
        target = f'Adres: {url}\nArama sorgusu: "{query}"' if query is not None else f"Video: {url}"
        message = f"YouTube işlemi: {label}\n\n{target}\n\nBu işlemi onaylıyor musun?"
        return self._request_confirmation("confirm_effect", message) is True

    def choose_document_path(self):
        """Ask Tk for a local destination, never write or issue a request."""
        target = self._request_confirmation("choose_document", None)
        return target if type(target) is str and target else None

    def _request_confirmation(self, event, payload):
        with self._confirmation_lock:
            if self._closed.is_set() or self._confirmation is not None:
                return False
            decision = self._confirmation = Future()
            self._events.put((event, (payload, decision)))
        return decision.result()

    def _answer_confirmation(self, decision, answer):
        with self._confirmation_lock:
            if self._confirmation is decision:
                self._confirmation = None
                decision.set_result(None if self._closed.is_set() else answer)

    def close(self):
        self._closed.set()
        if self._pdf_scan_stop is not None:
            self._pdf_scan_stop.set()
        if self._target_stop is not None:
            self._target_stop.set()
        with self._confirmation_lock:
            decision = self._confirmation
        if decision is not None:
            self._answer_confirmation(decision, False)
        if self._capture_stop is not None:
            self._capture_stop.set()
        self._requests.put(None)

    def _detach(self):
        # End UI input and close the window immediately. The application
        # thread still owns its scheduler drain after mainloop returns.
        self.close()
        if self._refresh_timer is not None:
            self.root.after_cancel(self._refresh_timer)
            self._refresh_timer = None
        self.root.destroy()

    def _consume(self, code, value):
        if code == "ready":
            self._text_origin, self._voice_origin, self._output, self._microphone, history = value
            reader = self._structured_preview
            suffixes = tuple(suffix for suffix in ('.pdf', '.docx', '.xlsx')
                             if reader is not None and reader.supports('fixture' + suffix))
            complete_pdf = callable(self._complete_pdf_lines())
            self.view = ConversationView(
                self.root, profile_id=self._text_origin.profile_id, session_id=self._text_origin.session_id,
                submit=self._submit, control=self._control, return_to_notepad=self._return_to_notepad,
                save_new_text=self._save_new_text, read_calculator_result=self._read_calculator_result,
                read_selected_file=self._submit_selected_file, list_selected_folder=self._submit_selected_folder,
                structured_file_suffixes=suffixes, structured_export=self._experimental_exports,
                worksheet_csv_export=self._experimental_exports and self._workbook_report_decoder is not None,
                pdf_png_export=self._experimental_pdf_png and callable(getattr(self._structured_preview, "pdf_raster", None)),
                image_pdf_export=self._experimental_image_pdf and callable(getattr(self._structured_preview, "image_pdf", None)),
                office_pdf_suffixes=tuple(self._office_pdf_converters),
                pdf_table_export=self._pdf_table_converter is not None,
                pdf_docx_export=self._pdf_docx_converter is not None,
                compare_revisions=(self._submit_revision_comparison if
                                   ".docx" in suffixes or complete_pdf or
                                   callable(self._folder_pdf_search or getattr(reader, "pdf_folder_search", None)) else None),
                pdf_revision_overview=complete_pdf,
                summarize_document=(self._submit_document_summary if
                                    any(suffix in (".pdf", ".docx") for suffix in suffixes) else None),
                read_pdf_text_range=(self._submit_pdf_text_range if self._pdf_text_range_available(reader)
                                     and ".pdf" in suffixes else None),
                pdf_summary_ocr=callable(getattr(reader, "pdf_summary_ocr", None)),
                search_pdf_passages=(self._submit_pdf_passages if complete_pdf
                                     and ".pdf" in suffixes else None),
                search_selected_pdf=(self._submit_pdf_search if reader is not None and reader.pdf_search is not None
                                     and '.pdf' in suffixes else None),
                full_search_selected_pdf=(self._submit_pdf_full_search if reader is not None and
                                          reader.pdf_full_search is not None and '.pdf' in suffixes else None),
                stop_full_pdf_search=self._stop_pdf_full_search,
                ocr_index_available=getattr(reader, "ocr_index_available", True),
                open_saved_notepad=self._open_saved_notepad, preview_last_output=self._preview_last_output,
                attach_text_file=self._attach_text_file, clear_text_attachment=self._clear_text_attachment,
                inspect_target=self._inspect_target, confirm_target=self._confirm_target,
                cancel_target=self._cancel_target, csv_report=self._submit_csv_report,
                csv_save=self._submit_csv_save, csv_compare=self._submit_csv_comparison,
                select_document_export=self._observe_document_export if self._document_export_enabled else None,
                save_document_export=self._submit_document_export if self._document_export_enabled else None,
                csv_combine=self._submit_csv_combine,
                search_workbooks=(self._submit_workbook_search if self._workbook_report_decoder is not None else None),
                draft_workbook_search=(self._submit_workbook_draft if self._workbook_report_decoder is not None else None),
                workbook_compare=(self._submit_workbook_comparison if self._workbook_report_decoder is not None
                                  else None),
                select_rename_file=self._select_rename_file,
                rename_selected_file=self._submit_selected_rename, select_move_file=self._select_relocation_file,
                select_move_destination=self._select_move_destination, move_selected_file=self._submit_selected_move,
                undo_move=self._undo_selected_move, quarantine_selected_file=self._submit_selected_quarantine,
                watch_selected_folder=self._submit_folder_watch,
                search_folder_content=self._submit_folder_search,
                folder_pdf_search=callable(self._folder_pdf_search or getattr(reader, "pdf_folder_search", None)),
                **({"folder_pdf_index": False} if self._folder_pdf_search is not None else {}),
                folder_word_search=".docx" in suffixes,
                draft_text_query=(self._submit_text_query_draft
                                 if (".docx" in suffixes or callable(getattr(reader, "pdf_folder_search", None)))
                                 else None),
            )
            self.view.frame.pack(fill="both", expand=True)
            for turn in history:
                if turn.request.text:
                    self._messages.append(Message(Speaker.USER, turn.request.text))
                if turn.reply:
                    self._messages.append(Message(Speaker.JARVIS, turn.reply))
        elif code == "verified_move":
            self._last_move = None if self._closed.is_set() else value
            if self.view is not None:
                self.view.offer_move_undo(self._last_move is not None)
        elif code == "clear_saved_text":
            with self._confirmation_lock:
                current = self._document_ticket is value
            if current and not self._closed.is_set() and self.view is not None:
                self.view.offer_saved_text(False, verify_only=False)
        elif code == "verified_output":
            saved, ticket = value
            with self._confirmation_lock:
                accepted = (ticket is not None and self._document_ticket is ticket and not self._closed.is_set())
                if accepted:
                    self._last_saved_output = saved
            if accepted and self.view is not None:
                self.view.offer_last_output(True)
        elif code == "saved_text":
            if not self._closed.is_set():
                saved, verify_only, ticket = value
                self._offer_saved_text(saved, verify_only=verify_only, ticket=ticket)
        elif code == "chat_target":
            request_id, operation, label, texts = value
            if (self._chat_target_request == request_id and self._busy
                    and not self._closed.is_set() and self.view is not None):
                self._chat_target_request = None
                self._busy = False
                if not self._inspect_target(operation, label, texts):
                    self._status = "Hedef önizlemesi hazırlanamadı. İşlem yapılmadı."
        elif code == "target_observed":
            self._busy = False
            stop, choice, preview = value
            if stop is self._target_stop and not self._closed.is_set():
                self._target_choice = choice
                if choice is None:
                    self._target_stop = None
                self.view.offer_target(preview, cancellable=choice is not None)
                self._status = ("Jarvis’e dön ve doğru pencereyse seçimi onayla." if choice is not None
                                else "Tek bir hedef doğrulanamadı. İşlem yapılmadı.")
        elif code == "target_finished":
            if value is self._target_stop and not self._closed.is_set():
                self._target_stop = self._target_choice = None
                self.view.offer_target("", cancellable=False)
        elif code == "calculator_result":
            self._busy = False
            if not self._closed.is_set() and self.view is not None:
                self.view.offer_calculator_result(value)
                self._status = ("Hesap Makinesi sonucu do\u011frulanamad\u0131." if value is None
                                else "Hesap sonucu al\u0131nd\u0131. Hen\u00fcz kaydedilmedi.")
        elif code == "text_query_draft_result":
            self._busy = False
            if not self._closed.is_set() and self.view is not None:
                self.view.offer_text_query_draft(value)
                if value:
                    self._messages.append(Message(Speaker.JARVIS, "Arama s\u00f6z\u00fc \u00f6nerileri: " + " / ".join(value)))
                    self._status = "Bir \u00f6neriyi belge aramas\u0131 veya PDF aday aramas\u0131nda kullanabilirsin. Belge hen\u00fcz a\u00e7\u0131lmad\u0131."
                else:
                    self._status = "\u00d6neri al\u0131namad\u0131. Dosya i\u00e7eri\u011fi ara ile metni elle girebilirsin."
        elif code == "workbook_draft_result":
            self._busy = False
            if self.view is not None and not self._closed.is_set():
                self.view.offer_workbook_draft(value)
                self._status = ("Filtre taslağı hazır. Klasörde Excel ara ile kontrol edip uygulayabilirsin."
                                if value is not None else "Taslak çıkmadı. İsteği netleştir veya sütunları elle gir.")
        elif code == "document_summary_result":
            self._finish_pdf_scan()
            self._busy = False
            if not self._closed.is_set():
                self._status = ("Kaynaklı özet alınamadı. Yerel model veya doğrulanmış alıntı bulunamadı."
                                if value is None else "Özet yalnız bu oturumda gösteriliyor.")
                if value is not None:
                    self._messages.append(Message(Speaker.JARVIS, value))
        elif code == "pdf_scan_progress":
            token, done, total = value
            if token is self._pdf_scan_stop and not token.is_set():
                self._status = f"Tam tarama: {done}/{total} sayfa okundu."
        elif code in ("selected_file_result", "selected_folder_result"):
            folder = code == "selected_folder_result"
            if not folder:
                self._finish_pdf_scan()
            self._busy = False
            if not self._closed.is_set():
                if folder:
                    value, entries = value
                    self._show_inventory_files(entries if value is not None else ())
                if value is None:
                    self._status = (f"Klasör doğrulanamadı veya {FOLDER_PREVIEW_MAX_ENTRIES} öğe sınırı aşıldı." if folder else
                                    "Seçilen dosya okunamadı. Dosya değişmiş, büyük veya biçimi desteklenmiyor olabilir.")
                else:
                    self._status = "Sonuç yalnızca bu oturumda, yerelde gösteriliyor."
                    header = "Yerel klasör envanteri" if folder else "Yerel dosya önizlemesi"
                    self._messages.append(Message(Speaker.JARVIS, header + "\n" + value))
        elif code == "folder_watch_result":
            self._busy = False
            if not self._closed.is_set():
                self._status = ("Klasör değişikliği doğrulanamadı." if value is None else
                                "Klasör sonucu yalnızca bu oturumda gösteriliyor.")
                if value is not None:
                    self._messages.append(Message(Speaker.JARVIS, "Yerel klasör izleme\n" + value))
        elif code == "folder_search_result":
            self._busy = False
            value, entries = value
            if not self._closed.is_set():
                self._show_inventory_files(entries if value is not None else ())
                self._status = ("Klasör içeriği aranamadı. Klasör değişmiş veya öğe sınırı aşılmış olabilir."
                                if value is None else "Arama sonucu yalnızca bu oturumda gösteriliyor.")
                if value is not None:
                    self._messages.append(Message(Speaker.JARVIS, "Yerel klasör içerik araması\n" + value))
        elif code == "csv_report_result":
            self._busy = False
            value, preview = value
            if not self._closed.is_set():
                self._csv_preview = preview
                if self.view is not None:
                    self.view.offer_csv_save(preview is not None)
                self._status = ("Rapor doğrulanamadı." if value is None else
                                "Yerel önizleme hazır. Dosyaya kaydedilmedi.")
                if value is not None:
                    title = "Excel raporu" if (preview is not None and
                                               isinstance(preview.selection, WorkbookReportInput)) else "CSV raporu"
                    self._messages.append(Message(Speaker.JARVIS, title + " önizlemesi\n" + value))
        elif code == "result":
            self._messages.append(Message(Speaker.JARVIS, value))
        elif code == "after_render":
            self._after_render.append(value)
        elif code == "reply":
            self._messages.append(Message(Speaker.JARVIS, value))
            self._busy = False
            self._status = ""
        elif code in ("notice", "request_status"):
            self._status = value
            if code == "request_status":
                self._busy = False
        elif code == "working":
            self._working = value
        elif code in ("final", "mic_error"):
            self._capture_stop = self._capture_ready = None
            if code == "mic_error":
                self._status = "Mikrofon akışı tamamlanamadı. Tekrar deneyebilir veya yazabilirsin."
            elif value is not None and not self._closed.is_set():
                self._messages.append(Message(Speaker.USER, value.text))
                self._status = ""
                self._busy = True
                self._requests.put(value)
        elif code == "confirm_effect":
            from tkinter import TclError, messagebox
            message, decision = value
            approved = False
            try:
                if not self._closed.is_set():
                    approved = messagebox.askyesno("JARVIS", message, default="no", parent=self.root)
            except TclError:
                pass  # A closed window cannot grant permission.
            finally:
                self._answer_confirmation(decision, approved)
        elif code == "choose_document":
            from tkinter import TclError
            _, decision = value
            target = None
            try:
                if not self._closed.is_set():
                    target = choose_new_text_path(self.root, "Sonucu yeni dosyaya kaydet ve Not Defteri\u2019nde a\u00e7")
            except TclError:
                pass
            finally:
                self._answer_confirmation(decision, target)
        elif code == "audio_done":
            self._audio_busy = False

    def _refresh(self, thread):
        self._refresh_timer = None
        # Render each durable delivery before draining the next one. A full
        # bounded history must never evict an unseen message before its ack.
        while not self._events.empty() and not self._after_render:
            self._consume(*self._events.get_nowait())
        if self.view is not None:
            activities = set()
            if self._working:
                activities.add(Activity.WORKING)
            elif self._busy:
                activities.add(Activity.THINKING)
            if self._capture_stop is not None:
                if self._capture_stop.is_set():
                    activities.add(Activity.THINKING)
                elif self._capture_ready.is_set():
                    activities.add(Activity.LISTENING)
                else:
                    activities.add(Activity.STARTING_CAPTURE)
            if self._output is not None:
                if self._output.speaking:
                    activities.add(Activity.SPEAKING)
                elif self._output.active:
                    activities.add(Activity.PREPARING_SPEECH)
            state = (tuple(self._messages), frozenset(activities), self._microphone is not None,
                     self._output is not None and self._output.available,
                     self._output is not None and self._output.muted, self._capture_stop is not None,
                     self._status)
            if state != self._previous:
                self._revision += 1
                if self.view.render(Snapshot(self._text_origin.profile_id, self._text_origin.session_id,
                                             self._revision, *state)) is True:
                    self._previous = state
                else:
                    # No delivery ack. The persisted result remains pending.
                    self._after_render.clear()
            while self._after_render and not self._closed.is_set():
                callback = self._after_render.popleft()
                try:
                    callback()
                except (OSError, ValueError):
                    self.notice("Teslim bilgisi kaydedilemedi. İşlem tekrar yürütülmeyecek.")
        if self._closed.is_set() and not thread.is_alive():
            if self.view is None and self.exit_code != 0:
                from tkinter import messagebox

                messagebox.showerror("JARVIS", "Konuşma oturumu başlatılamadı.", parent=self.root)
            self.root.destroy()
        else:
            self._refresh_timer = self.root.after(30, self._refresh, thread)

    def run(self, session):
        def work():
            try:
                self.exit_code = session(self)
            except Exception:
                self.notice("Oturum tamamlanamadı.")
            finally:
                self._closed.set()

        thread = Thread(target=work)
        self.root.title("JARVIS")
        self.root.minsize(650, 460)
        self.root.protocol("WM_DELETE_WINDOW", self._detach)
        thread.start()
        self._refresh(thread)
        self.root.mainloop()
        self.close()
        thread.join()
        if self._capture_thread is not None:
            self._capture_thread.join(timeout=2)
            if self._capture_thread.is_alive():
                return 1
        return self.exit_code
