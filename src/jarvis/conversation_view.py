"""The shared desktop view. No runtime, memory, routing or effect authority.
The shared session owner supplies complete snapshots and receives typed controls.
Call render only from the GUI thread. No private history is written by this view.
"""
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable

from .file_changes import DOCUMENT_SEARCH_FORMATS, RELOCATION_SUFFIXES, folder_search_filters
from .file_documents import local_search_key
from .file_identity import FileObservationError


def inventory_matches(names, query):
    """Literal local lookup. Keep the original row identity through filtering."""
    needle = local_search_key(query.strip())
    return tuple((index, name) for index, name in enumerate(names) if needle in local_search_key(name))


def choose_folder_search_options(parent, *, pdf=False, phrases=(), word=False, pdf_index=True):
    from tkinter import BooleanVar, StringVar, messagebox, simpledialog, ttk

    both_formats = "PDF ve Word"

    class SearchDialog(simpledialog.Dialog):
        def body(self, frame):
            has_draft = bool(phrases) and (pdf or word)
            labels = ("Aranacak metin", "Dosya türü (isteğe bağlı)",
                      "Son değiştirme: başlangıç (YYYY-AA-GG)",
                      "Son değiştirme: bitiş (YYYY-AA-GG)")
            self.query_text = StringVar(master=frame)
            query_control = (ttk.Combobox(frame, width=34, values=phrases, textvariable=self.query_text) if has_draft
                             else ttk.Entry(frame, width=34, textvariable=self.query_text))
            formats = ("Tümü", "TXT", "MD", "CSV") + (("PDF",) if pdf else ()) + (("DOCX",) if word else ())
            if pdf and word:
                formats += (both_formats,)
            self.controls = (query_control,
                             ttk.Combobox(frame, values=formats, state="readonly"),
                             ttk.Entry(frame), ttk.Entry(frame))
            self.controls[1].current(4 if has_draft else 0)
            if has_draft:
                query_control.set(phrases[0])
            for row, (label, control) in enumerate(zip(labels, self.controls, strict=True)):
                ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=4, pady=3)
                control.grid(row=row, column=1, sticky="ew", padx=4, pady=3)
            self.required = None
            if pdf or word:
                ttk.Label(frame, text="Ayn\u0131 sat\u0131r veya b\u00f6l\u00fcmde zorunlu ikinci ifade").grid(
                    row=8, column=0, sticky="w", padx=4, pady=3)
                self.required = ttk.Entry(frame, width=34)
                self.required.grid(row=8, column=1, sticky="ew", padx=4, pady=3)
            self.index = ttk.Combobox(frame, values=("Normal arama", "Yerel Word/PDF indeksi kullan", "İndeksi temizle"),
                                      state="readonly", width=33)
            self.index.current(0)
            ttk.Label(frame, text="İndeks (isteğe bağlı)").grid(row=6, column=0, sticky="w", padx=4, pady=3)
            self.index.grid(row=6, column=1, sticky="ew", padx=4, pady=3)
            ttk.Label(frame, text= "Yalnız son seçilen Word, PDF (OCR dahil) veya Excel klasörünün arama terimleri yerel profilde saklanır. "
                                  "İndeks temizleme asıl dosyaları değiştirmez.", wraplength=360).grid(
                row=7, columnspan=2, sticky="w", padx=4, pady=3)
            self.all_phrases = BooleanVar(master=frame, value=has_draft and len(phrases) > 1)
            if has_draft and len(phrases) > 1:
                ttk.Checkbutton(frame, text="Di\u011fer \u00f6nerileri de yerelde ara (adaylar\u0131 g\u00f6ster)",
                                variable=self.all_phrases).grid(row=4, columnspan=2, sticky="w", pady=4)
                self.preview_terms = StringVar(master=frame)
                ttk.Label(frame, textvariable=self.preview_terms, wraplength=360).grid(
                    row=5, columnspan=2, sticky="w", padx=8)
                def update_terms(*_):
                    query = self.query_text.get().strip()
                    terms = (query, *self.other_phrases(query)) if self.all_phrases.get() else (query,)
                    self.preview_terms.set("\\n".join(terms))
                def choose_format(_):
                    if self.controls[1].get() not in ("PDF", "DOCX", both_formats):
                        self.all_phrases.set(False)
                self.controls[1].bind("<<ComboboxSelected>>", choose_format)
                self.query_text.trace_add("write", update_terms)
                self.all_phrases.trace_add("write", update_terms)
                update_terms()
            return self.controls[0]

        def other_phrases(self, query):
            key = local_search_key(query)
            proposed = phrases if any(local_search_key(term) == key for term in phrases) else phrases[1:]
            return tuple(term for term in proposed if local_search_key(term) != key)[:2]

        def validate(self):
            query, kind, start, end = (control.get().strip() for control in self.controls)
            suffix = (DOCUMENT_SEARCH_FORMATS if kind == both_formats else
                      None if self.controls[1].current() == 0 else f".{kind.lower()}")
            try:
                folder_search_filters(suffix, start or None, end or None)
            except FileObservationError:
                messagebox.showwarning("Arama filtresi",
                                       "Tarihleri YYYY-AA-GG biçiminde, başlangıçtan bitişe doğru gir.",
                                       parent=self)
                return False
            if not 1 <= len(query) <= 160 or not query.isprintable():
                messagebox.showwarning("Aranacak metin", "1 ile 160 karakter arasında bir metin gir.", parent=self)
                return False
            options = dict(suffix=suffix, modified_from=start or None, modified_to=end or None)
            mode = self.index.current()
            if mode == 1:
                if not pdf_index and (suffix == ".pdf" or suffix == DOCUMENT_SEARCH_FORMATS):
                    messagebox.showwarning("Yerel indeks",
                                           "Bu PDF araması için Normal arama seç.", parent=self)
                    return False
                if suffix not in (*DOCUMENT_SEARCH_FORMATS, DOCUMENT_SEARCH_FORMATS):
                    messagebox.showwarning("Yerel indeks", "İndeksli arama için PDF, DOCX veya ikisini birlikte seç.", parent=self)
                    return False
                options["index_mode"] = "use"
            elif mode == 2:
                options["index_mode"] = "clear"
            if self.all_phrases.get():
                if suffix not in (*DOCUMENT_SEARCH_FORMATS, DOCUMENT_SEARCH_FORMATS) or not 2 <= len(phrases) <= 3:
                    messagebox.showwarning("Arama önerileri", "PDF, DOCX veya ikisini birlikte seç.", parent=self)
                    return False
                options["alternative_phrases"] = self.other_phrases(query)
            required = self.required.get().strip() if self.required is not None else ""
            if required:
                if (suffix not in (*DOCUMENT_SEARCH_FORMATS, DOCUMENT_SEARCH_FORMATS)
                        or mode == 1 or self.all_phrases.get() or not 2 <= len(required) <= 160
                        or not required.isprintable() or local_search_key(required) == local_search_key(query)):
                    messagebox.showwarning("Zorunlu ikinci ifade",
                                           "PDF, Word veya ikisini birlikte ve normal arama se\u00e7; di\u011fer \u00f6nerileri kapat. "
                                           "2–160 karakterlik farkl\u0131 bir ifade yaz.", parent=self)
                    return False
                options["required_phrase"] = required
            self.result = (query, options)
            return True

    return SearchDialog(parent, "Dosya içeriği ara").result


def choose_workbook_folder_options(parent, draft=None):
    """One dialog for cell text lookup or explicit row filters."""
    from tkinter import messagebox, simpledialog, ttk

    from .document_report import WorkbookRowFilter

    class WorkbookSearchDialog(simpledialog.Dialog):
        def body(self, frame):
            self.query = ttk.Entry(frame, width=36)
            ttk.Label(frame, text="Metin aramak için").grid(row=0, column=0, sticky="w", padx=4, pady=4)
            self.query.grid(row=0, column=1, sticky="ew", padx=4, pady=4)
            ttk.Label(frame, text="Veya satır filtrele (başlıklar ilk satırda olmalı):").grid(
                row=1, column=0, columnspan=2, sticky="w", padx=4, pady=(8, 4))
            for column, label in enumerate(("Sütun başlığı", "Tam eşleşecek değer")):
                ttk.Label(frame, text=label).grid(row=2, column=column, sticky="w", padx=4, pady=2)
            self.criteria = []
            for row in range(3, 7):
                pair = (ttk.Entry(frame), ttk.Entry(frame))
                for column, entry in enumerate(pair):
                    entry.grid(row=row, column=column, sticky="ew", padx=4, pady=2)
                self.criteria.append(pair)
            self.output = ttk.Entry(frame)
            ttk.Label(frame, text="Gösterilecek sütunun başlığı").grid(row=7, column=0, sticky="w", padx=4, pady=5)
            self.output.grid(row=7, column=1, sticky="ew", padx=4, pady=5)
            if draft is not None:
                ttk.Label(frame, text="Gemini taslağı: başlık ve değerleri kontrol et; istersen değiştir.").grid(
                    row=8, column=0, columnspan=2, sticky="w", padx=4, pady=4)
                for pair, values in zip(self.criteria, draft.conditions):
                    for entry, value in zip(pair, values, strict=True):
                        entry.insert(0, value)
                self.output.insert(0, draft.result_column)
            self.index = ttk.Combobox(frame, values=("Normal arama", "Yerel Excel indeksi kullan", "İndeksi temizle"),
                                      state="readonly", width=33)
            self.index.current(0)
            ttk.Label(frame, text="İndeks (isteğe bağlı)").grid(row=9, column=0, sticky="w", padx=4, pady=3)
            self.index.grid(row=9, column=1, sticky="ew", padx=4, pady=3)
            ttk.Label(frame, text="İndeks yalnız hücre metni adayları içindir; satır filtresi özgün veriyi okur. "
                                  "Son seçilen Word, PDF veya Excel klasörünün terimleri yerel profilde kalır.",
                      wraplength=360).grid(row=10, columnspan=2, sticky="w", padx=4)
            return self.query

        def validate(self):
            query, output = self.query.get().strip(), self.output.get().strip()
            pairs = tuple((left.get().strip(), right.get().strip()) for left, right in self.criteria)
            conditions = tuple(pair for pair in pairs if any(pair))
            try:
                if conditions or output:
                    if query:
                        raise FileObservationError("choose_one_workbook_search_mode")
                    self.result = ("", WorkbookRowFilter(conditions, output))
                elif 1 <= len(query) <= 160 and query.isprintable():
                    self.result = (query, None)
                else:
                    raise FileObservationError("empty_workbook_search")
            except FileObservationError:
                messagebox.showwarning(
                    "Excel araması",
                    "Ya yalnız arama metni yaz ya da sütun/değer çiftlerini ve gösterilecek sütunu doldur.",
                    parent=self,
                )
                return False
            mode = self.index.current()
            if mode == 1 and self.result[1] is not None:
                messagebox.showwarning("Excel indeksi", "Satır filtresi için normal arama kullan.", parent=self)
                return False
            if mode in (1, 2):
                self.result += ("use" if mode == 1 else "clear",)
            return True

    return WorkbookSearchDialog(parent, "Klasörde Excel ara").result


def choose_new_text_path(parent, title):
    from tkinter import filedialog

    return filedialog.asksaveasfilename(
        parent=parent, title=title, defaultextension=".txt",
        filetypes=[("Metin dosyas\u0131", "*.txt")], confirmoverwrite=False,
    )


class Activity(Enum):
    STARTING_CAPTURE = 'Mikrofon açılıyor'
    LISTENING = 'Dinliyor'
    THINKING = 'Düşünüyor'
    PREPARING_SPEECH = 'Ses hazırlanıyor'
    SPEAKING = 'Konuşuyor'
    WORKING = 'Çalışıyor'


class Speaker(Enum):
    USER = 'Sen'
    JARVIS = 'JARVIS'


FIND_VISIBLE_TEXT = "pc.find_visible_text"


class Control(Enum):
    BEGIN_CAPTURE = 'begin_capture'
    END_CAPTURE = 'end_capture'
    STOP_SPEECH = 'stop_speech'
    MUTE = 'mute'
    UNMUTE = 'unmute'


@dataclass(frozen=True, slots=True)
class Message:
    speaker: Speaker
    text: str = field(repr=False)

    def __post_init__(self):
        if not isinstance(self.speaker, Speaker) or type(self.text) is not str or not self.text.strip():
            raise ValueError('invalid message')


@dataclass(frozen=True, slots=True)
class Snapshot:
    profile_id: str
    session_id: str
    revision: int
    messages: tuple[Message, ...] = field(repr=False)
    activities: frozenset[Activity] = frozenset()
    microphone_available: bool = False
    speaker_available: bool = False
    muted: bool = False
    capture_open: bool = False
    notice: str = ""

    def __post_init__(self):
        if not all(type(x) is str and x.strip() for x in (self.profile_id, self.session_id)):
            raise ValueError('invalid scope')
        if type(self.revision) is not int or self.revision < 0:
            raise ValueError('invalid revision')
        if type(self.messages) is not tuple or not all(isinstance(x, Message) for x in self.messages):
            raise ValueError('invalid messages')
        if type(self.activities) is not frozenset or not all(isinstance(x, Activity) for x in self.activities):
            raise ValueError('invalid activities')
        if not all(type(x) is bool for x in (self.microphone_available, self.speaker_available, self.muted, self.capture_open)):
            raise ValueError('invalid voice flags')


def status_text(snapshot: Snapshot) -> str:
    """Present actual owner observations; overlapping activities stay visible."""
    labels = [a.value for a in Activity if a in snapshot.activities]
    if not snapshot.microphone_available and not snapshot.speaker_available:
        labels.append('Ses kullanılamıyor')
    else:
        if not snapshot.microphone_available:
            labels.append('Mikrofon kullanılamıyor')
        if not snapshot.speaker_available:
            labels.append('Hoparlör kullanılamıyor')
    if snapshot.muted:
        labels.append('Ses kapalı')
    if snapshot.notice:
        labels.append(snapshot.notice)
    return ' · '.join(labels) or 'Hazır'


def request_available(snapshot: Snapshot) -> bool:
    return not snapshot.capture_open and not snapshot.activities & {Activity.THINKING, Activity.WORKING}


def control_available(snapshot: Snapshot, control: Control) -> bool:
    if control is Control.BEGIN_CAPTURE:
        return snapshot.microphone_available and request_available(snapshot)
    if control is Control.END_CAPTURE:
        return snapshot.capture_open
    if control is Control.STOP_SPEECH:
        return bool(snapshot.activities & {Activity.PREPARING_SPEECH, Activity.SPEAKING})
    if control in (Control.MUTE, Control.UNMUTE):
        return snapshot.speaker_available
    return False


class ViewBinding:
    """Scope-bound view projection; not the session state or authorization."""
    def __init__(self, profile_id: str, session_id: str):
        if not all(type(x) is str and x.strip() for x in (profile_id, session_id)):
            raise ValueError('invalid scope')
        self._scope = (profile_id, session_id)
        self._snapshot: Snapshot | None = None

    def accept(self, snapshot: Snapshot) -> bool:
        if not isinstance(snapshot, Snapshot):
            raise TypeError('typed snapshot required')
        if (snapshot.profile_id, snapshot.session_id) != self._scope:
            return False
        if self._snapshot is not None and snapshot.revision <= self._snapshot.revision:
            return False
        self._snapshot = snapshot
        return True

    @property
    def snapshot(self):
        return self._snapshot


class ConversationView:
    """Embeddable Tk view, no mainloop or worker creation of its own.

    Callbacks must enqueue requests to the single owner without blocking the UI.
    Return True from submit only if the request was accepted for processing, not
    because an effect happened. Owner validates every control and updates view.
    Destroy/recreate binding on authenticated scope change.
    """
    def __init__(self, parent, *, profile_id: str, session_id: str,
                 submit: Callable[[str], bool], control: Callable[[Control], None],
                 return_to_notepad: Callable[[], bool] | None = None,
                 save_new_text: Callable[[str, str], bool] | None = None,
                 read_calculator_result: Callable[[], bool] | None = None,
                 read_selected_file: Callable[[str], bool] | None = None,
                 structured_file_suffixes: tuple[str, ...] = (), structured_export: bool = False,
                 worksheet_csv_export: bool = False, pdf_png_export: bool = False,
                 image_pdf_export: bool = False, office_pdf_suffixes: tuple[str, ...] = (), pdf_table_export: bool = False,
                 pdf_docx_export: bool = False, search_selected_pdf=None, search_pdf_passages=None, summarize_document=None,
                 read_pdf_text_range=None,
                 full_search_selected_pdf=None, stop_full_pdf_search=None,
                 list_selected_folder: Callable[[str], bool] | None = None,
                 open_saved_notepad: Callable[[], bool] | None = None,
                 preview_last_output: Callable[[], bool] | None = None,
                 attach_text_file: Callable[[str], bool] | None = None,
                 clear_text_attachment: Callable[[], None] | None = None,
                 inspect_target: Callable[[str], bool] | None = None,
                 confirm_target: Callable[[], bool] | None = None,
                 cancel_target: Callable[[], None] | None = None,
                 csv_report: Callable[[tuple[str, ...], str, str], bool] | None = None,
                 csv_save: Callable[[str], bool] | None = None,
                 select_rename_file=None, rename_selected_file=None, select_move_file=None,
                 select_move_destination=None, move_selected_file=None, undo_move=None, quarantine_selected_file=None,
                 watch_selected_folder=None, csv_compare=None, search_folder_content=None, folder_pdf_search=False, folder_word_search=False,
                 folder_pdf_index=True,
                 draft_text_query=None,
                 csv_combine=None, workbook_compare=None, compare_revisions=None, pdf_revision_overview=False,
                 select_document_export=None, save_document_export=None, search_workbooks=None, draft_workbook_search=None):
        from tkinter import ttk

        self.binding = ViewBinding(profile_id, session_id)
        self._submit, self._control, self._save_new_text = submit, control, save_new_text
        controls = self._build_conversation(parent, return_to_notepad, open_saved_notepad, save_new_text)
        documents = None
        if (read_selected_file is not None or read_pdf_text_range is not None or list_selected_folder is not None
                or preview_last_output is not None or attach_text_file is not None or csv_report is not None
                or csv_save is not None or select_rename_file is not None
                or csv_compare is not None or csv_combine is not None or workbook_compare is not None
                or compare_revisions is not None or search_pdf_passages is not None
                or search_workbooks is not None
                or (select_document_export is not None and save_document_export is not None)):
            documents = ttk.Frame(self.frame)
            documents.grid(row=8, column=0, sticky="w", pady=(6, 0))
        structured_patterns = self._build_document_readers(
            documents, structured_file_suffixes, read_selected_file, read_pdf_text_range)
        self._build_document_summary(documents, structured_file_suffixes, summarize_document)
        self._build_workbook_search(documents, search_workbooks, draft_workbook_search)
        self._build_pdf_search(documents, read_selected_file, search_pdf_passages, search_selected_pdf,
                               full_search_selected_pdf, stop_full_pdf_search)
        self._build_reports(documents, csv_report, csv_compare, csv_combine, workbook_compare)
        self._build_revision_comparison(documents, compare_revisions, pdf_revision_overview)
        self._build_document_export(documents, structured_patterns, structured_export, worksheet_csv_export,
                                    pdf_png_export, image_pdf_export, office_pdf_suffixes, pdf_table_export,
                                    pdf_docx_export, select_document_export, save_document_export)
        self._build_report_save(documents, csv_save)
        self._build_relocation(documents, select_rename_file, rename_selected_file, select_move_file,
                               select_move_destination, move_selected_file, undo_move, quarantine_selected_file)
        self._build_local_sources(documents, preview_last_output, attach_text_file, clear_text_attachment,
                                  watch_selected_folder)
        search_inventory = self._build_folder_inventory(documents, list_selected_folder)
        self._build_folder_search(search_inventory, search_folder_content, folder_pdf_search, folder_word_search,
                                  folder_pdf_index, draft_text_query, search_pdf_passages)
        self._inventory_names = ()
        self._inventory_supported = ()
        self._inventory_rows = ()
        self._build_calculator(controls, read_calculator_result)
        self._build_screen_targets(inspect_target, confirm_target, cancel_target)
        self.entry.state(['disabled'])
        self.send.state(['disabled'])

    def _build_conversation(self, parent, return_to_notepad, open_saved_notepad, save_new_text):
        import tkinter as tk
        from tkinter import ttk

        self.frame = ttk.Frame(parent, padding=12)
        self.frame.columnconfigure(0, weight=1)
        self.frame.rowconfigure(2, weight=1)
        ttk.Label(self.frame, text='JARVIS', font=('Segoe UI', 18, 'bold')).grid(row=0, column=0, sticky='w')
        self.status = ttk.Label(self.frame, text='Bağlantı bekleniyor')
        self.status.grid(row=1, column=0, sticky='w', pady=(4, 10))
        transcript = ttk.Frame(self.frame)
        transcript.grid(row=2, column=0, sticky='nsew')
        transcript.columnconfigure(0, weight=1)
        transcript.rowconfigure(0, weight=1)
        self.history = tk.Text(transcript, wrap='word', state='disabled', height=14, undo=False)
        self.history.grid(row=0, column=0, sticky='nsew')
        scroll = ttk.Scrollbar(transcript, command=self.history.yview)
        scroll.grid(row=0, column=1, sticky='ns')
        self.history.configure(yscrollcommand=scroll.set)
        self.history.tag_configure('name', font=('Segoe UI', 10, 'bold'))
        compose = ttk.Frame(self.frame)
        compose.grid(row=3, column=0, sticky='ew', pady=(10, 6))
        compose.columnconfigure(0, weight=1)
        self.entry = ttk.Entry(compose)
        self.entry.grid(row=0, column=0, sticky='ew')
        self.entry.bind('<Return>', self._send)
        self.send = ttk.Button(compose, text='Gönder', command=self._send)
        self.send.grid(row=0, column=1, padx=(6, 0))
        controls = ttk.Frame(self.frame)
        controls.grid(row=4, column=0, sticky='w')
        self.capture = ttk.Button(controls, text='Konuş', command=self._capture)
        self.stop = ttk.Button(controls, text='Sesi kes', command=lambda: self._dispatch(Control.STOP_SPEECH))
        self.mute = ttk.Button(controls, text='Sesi kapat', command=self._mute)
        for button in (self.capture, self.stop, self.mute):
            button.pack(side='left', padx=(0, 6))
            button.state(['disabled'])
        self.notepad = None
        if return_to_notepad is not None:
            self.notepad = ttk.Button(controls, text='Not Defteri\u2019ne d\u00f6n', command=return_to_notepad)
            self.notepad.pack(side='left', padx=(0, 6))
            self.notepad.state(['disabled'])
        self.saved_notepad = None
        self._saved_text_available = False
        if open_saved_notepad is not None:
            self.saved_notepad = ttk.Button(
                controls, text='Kaydedileni aç', command=open_saved_notepad)
            self.saved_notepad.pack(side='left', padx=(0, 6))
            self.saved_notepad.state(['disabled'])
        self.save_text = None
        if save_new_text is not None:
            self.save_text = ttk.Button(compose, text='Yeni dosyaya kaydet', command=self._save_entry)
            self.save_text.grid(row=0, column=2, padx=(6, 0))
            self.save_text.state(['disabled'])
        return controls

    def _build_calculator(self, controls, read_calculator_result):
        from tkinter import ttk

        self.calculator = None
        self._local_result = None
        if read_calculator_result is not None:
            self.calculator = ttk.Button(controls, text='Hesap sonucunu al', command=read_calculator_result)
            self.calculator.pack(side='left', padx=(0, 6))
            self.calculator.state(['disabled'])
            self.calculator_save = ttk.Button(
                controls, text='Sonucu kaydet', command=lambda: self._save_entry(self._local_result))
            self.calculator_save.pack(side='left', padx=(0, 6))
            self.calculator_save.state(['disabled'])
            self.calculator_preview = ttk.Label(self.frame)
            self.calculator_preview.grid(row=5, column=0, sticky='w')

    def _build_screen_targets(self, inspect_target, confirm_target, cancel_target):
        from tkinter import ttk

        self.target = None
        self._target_pending = False
        if inspect_target is not None:
            self._inspect_target = inspect_target
            search = ttk.Frame(self.frame)
            search.grid(row=6, column=0, sticky="ew", pady=(6, 0))
            self.target = ttk.Button(search, text="Arama sonucu seç", command=self._search_name)
            self.target_menu = ttk.Button(search, text="Menüyü aç", command=self._menu_name)
            self.target_form = ttk.Button(search, text="İki alan doldur", command=self._form_fields)
            self.target_read = ttk.Button(search, text="Ekranda metin bul", command=self._visible_text)
            self.target_confirm = ttk.Button(search, text="Onayla", command=confirm_target)
            self.target_cancel = ttk.Button(search, text="İptal", command=cancel_target)
            for button in (self.target, self.target_menu, self.target_form, self.target_read,
                           self.target_confirm, self.target_cancel):
                button.pack(side="left", padx=(0, 6))
                button.state(["disabled"])
            self.target_preview = ttk.Label(self.frame, wraplength=540)
            self.target_preview.grid(row=7, column=0, sticky="w")

    def _build_document_readers(self, documents, structured_file_suffixes, read_selected_file,
                                read_pdf_text_range):
        from tkinter import ttk

        structured_file_preview = bool(structured_file_suffixes)
        structured_patterns = ' '.join('*' + suffix for suffix in structured_file_suffixes)
        self.selected_file = None
        if read_selected_file is not None:
            from tkinter import filedialog

            def choose_file():
                path = filedialog.askopenfilename(
                    parent=self.frame,
                    title="Yerel belge seç" if structured_file_preview else "Yerel metin dosyası seç",
                    filetypes=([("Desteklenen belgeler", "*.txt *.md *.csv " + structured_patterns)]
                               if structured_file_preview else [("Metin dosyaları", "*.txt *.md *.csv")]),
                )
                if path:
                    read_selected_file(path)

            label = "Belge oku" if structured_file_preview else "Metin dosyası oku"
            self.selected_file = ttk.Button(documents, text=label, command=choose_file)
            self.selected_file.pack(side="left", padx=(0, 6))
            self.selected_file.state(["disabled"])
        self.pdf_text_range = None
        if read_pdf_text_range is not None:
            from tkinter import filedialog, messagebox, simpledialog
            from .file_documents import PDF_TEXT_RANGE_MAX_PAGES, checked_pdf_page_range

            def choose_pdf_text_range():
                path = filedialog.askopenfilename(parent=self.frame, title="Metinli PDF se\u00e7",
                                                  filetypes=[("PDF", "*.pdf")])
                if not path:
                    return
                raw = simpledialog.askstring("PDF metin d\u00f6k\u00fcm\u00fc",
                                             f"Sayfa veya aral\u0131k (\u00f6r. 193-200, en fazla {PDF_TEXT_RANGE_MAX_PAGES} sayfa). "
                                             "Yaln\u0131zca metinli PDF; OCR ve model kullan\u0131lmaz.",
                                             parent=self.frame)
                if raw is None:
                    return
                parts = tuple(part.strip() for part in raw.split("-"))
                try:
                    if not 1 <= len(parts) <= 2 or not all(
                            part.isascii() and part.isdigit() and len(part) <= 3 for part in parts):
                        raise ValueError("invalid_pdf_text_range")
                    first, last = checked_pdf_page_range(int(parts[0]), int(parts[-1]))
                except ValueError:
                    messagebox.showwarning("PDF sayfa aral\u0131\u011f\u0131",
                                           f"1\u2013200 aras\u0131nda en fazla {PDF_TEXT_RANGE_MAX_PAGES} ard\u0131\u015f\u0131k sayfa se\u00e7.",
                                           parent=self.frame)
                    return
                read_pdf_text_range(path, first, last)

            self.pdf_text_range = ttk.Button(documents, text="PDF metin d\u00f6k\u00fcm\u00fc", command=choose_pdf_text_range)
            self.pdf_text_range.pack(side="left", padx=(0, 6))
            self.pdf_text_range.state(["disabled"])
        return structured_patterns

    def _build_document_summary(self, documents, structured_file_suffixes, summarize_document):
        import tkinter as tk
        from tkinter import ttk

        self.document_summary = None
        if summarize_document is not None:
            from tkinter import filedialog, simpledialog

            def choose_summary():
                patterns = " ".join("*" + suffix for suffix in structured_file_suffixes
                                    if suffix in (".pdf", ".docx"))
                path = filedialog.askopenfilename(parent=self.frame, title="Özetlenecek belgeyi seç",
                                                  filetypes=[("PDF ve Word", patterns)])
                pdf = bool(path) and Path(path).suffix.casefold() == ".pdf"
                draft = self._text_query_draft
                if path and (pdf or draft):
                    class SummaryOptions(simpledialog.Dialog):
                        def body(dialog, frame):
                            dialog.whole = tk.BooleanVar(master=frame, value=pdf)
                            if pdf:
                                ttk.Checkbutton(frame, text="PDF metin katman\u0131n\u0131 ba\u015ftan sona tara",
                                                variable=dialog.whole).pack(anchor="w")
                                ttk.Label(frame, wraplength=360,
                                          text="En fazla 200 sayfa ve 2 MiB. OCR yap\u0131lmaz. "
                                               "Tek sayfa se\u00e7mek i\u00e7in i\u015fareti kald\u0131r.").pack(anchor="w")
                            ttk.Label(frame, text="Odak ifadesi (iste\u011fe ba\u011fl\u0131)").pack(anchor="w")
                            if draft:
                                ttk.Label(frame, wraplength=360,
                                          text="Bir terim se\u00e7 veya kendin yaz. Belge yerelde kal\u0131r."
                                          ).pack(anchor="w")
                                dialog.focus_entry = ttk.Combobox(frame, width=40, values=draft)
                            else:
                                dialog.focus_entry = ttk.Entry(frame, width=40)
                            dialog.focus_entry.pack(fill="x")
                            return dialog.focus_entry

                        def apply(dialog):
                            dialog.result = (dialog.focus_entry.get(), dialog.whole.get())

                    options = SummaryOptions(self.frame, "Kaynakl\u0131 \u00f6zet").result
                    if options is not None:
                        focus, whole_pdf = options
                        if summarize_document(path, focus=focus, whole_pdf=whole_pdf) and draft:
                            self.offer_text_query_draft(None)
                elif path:
                    focus = simpledialog.askstring(
                        "Kaynaklı özet", "Belgenin önizlemesi özetlenir. Odak konusu yoksa boş bırak.", parent=self.frame,
                    )
                    if focus is not None:
                        summarize_document(path, focus=focus)

            self.document_summary = ttk.Button(documents, text="Kaynaklı özet", command=choose_summary)
            self.document_summary.pack(side="left", padx=(0, 6))
            self.document_summary.state(["disabled"])

    def _build_workbook_search(self, documents, search_workbooks, draft_workbook_search):
        from tkinter import ttk

        self.workbook_search = self.workbook_folder_search = self.workbook_draft_button = None
        self._workbook_draft = None
        if search_workbooks is not None:
            from tkinter import filedialog, simpledialog

            def choose_workbook_search():
                paths = filedialog.askopenfilenames(parent=self.frame, title="Aranacak Excel dosyalarını seç",
                                                    filetypes=[("Excel", "*.xlsx")])
                if paths:
                    query = simpledialog.askstring("Excel'de ara", "Aranacak metin:", parent=self.frame)
                    if query and query.strip():
                        search_workbooks(tuple(paths), query)

            self.workbook_search = ttk.Button(documents, text="Excel dosyalarında ara", command=choose_workbook_search)
            self.workbook_search.pack(side="left", padx=(0, 6))
            self.workbook_search.state(["disabled"])

            def choose_workbook_folder():
                folder = filedialog.askdirectory(parent=self.frame, title="Excel dosyalarının aranacağı klasörü seç",
                                                 mustexist=True)
                if folder:
                    draft = self._workbook_draft
                    self.offer_workbook_draft(None)
                    options = choose_workbook_folder_options(self.frame, draft) if draft else choose_workbook_folder_options(self.frame)
                    if options is not None:
                        query, row_filter, *index = options
                        search_workbooks(folder, query, row_filter=row_filter,
                                         **({"index_mode": index[0]} if index else {}))

            self.workbook_folder_search = ttk.Button(documents, text="Klasörde Excel ara", command=choose_workbook_folder)
            self.workbook_folder_search.pack(side="left", padx=(0, 6))
            self.workbook_folder_search.state(["disabled"])
            if draft_workbook_search is not None:
                def ask_workbook_draft():
                    text = simpledialog.askstring(
                        "Gemini ile filtre taslağı",
                        "Yalnız yazdığın cümle Gemini’ye gider. Özel bilgi yazma. Dosya okunmaz.",
                        parent=self.frame,
                    )
                    if text and text.strip():
                        if draft_workbook_search(text):
                            self.offer_workbook_draft(None)
                        else:
                            from tkinter import messagebox
                            messagebox.showwarning("Excel filtresi", "Kısa bir cümle gir ve özel bilgi kullanma.",
                                                   parent=self.frame)
                self.workbook_draft_button = ttk.Button(documents, text="Excel filtre taslağı", command=ask_workbook_draft)
                self.workbook_draft_button.pack(side="left", padx=(0, 6))
                self.workbook_draft_button.state(["disabled"])

    def _build_pdf_search(self, documents, read_selected_file, search_pdf_passages, search_selected_pdf,
                          full_search_selected_pdf, stop_full_pdf_search):
        from tkinter import filedialog, ttk

        self.pdf_search = self.pdf_full_search = self.pdf_full_stop = self.pdf_passage_search = None
        if search_pdf_passages is not None:
            from tkinter import filedialog, simpledialog, messagebox

            def choose_pdf_passages():
                path = filedialog.askopenfilename(parent=self.frame, title="Aranacak metinli PDF'yi se\u00e7",
                                                  filetypes=[("PDF", "*.pdf")])
                if not path:
                    return
                draft = self._text_query_draft

                class PassageOptions(simpledialog.Dialog):
                    def body(dialog, frame):
                        labels = ("\u0130ngilizce arama ifadesi", "\u0130kinci ifade (iste\u011fe ba\u011fl\u0131)",
                                  "Birebir aranacak kod (iste\u011fe ba\u011fl\u0131)")
                        entries = []
                        for line, label in enumerate(labels):
                            ttk.Label(frame, text=label).grid(row=line, column=0, sticky="w", padx=4, pady=3)
                            entry = ttk.Entry(frame, width=36)
                            entry.grid(row=line, column=1, sticky="ew", padx=4)
                            if line < 2 and line < len(draft):
                                entry.insert(0, draft[line])
                            entries.append(entry)
                        dialog.entries = entries
                        return entries[0]

                    def validate(dialog):
                        first, second, code = (entry.get().strip() for entry in dialog.entries)
                        if (not first or any(len(t) > 100 or (t and not t.isprintable()) for t in (first, second))
                                or (code and (len(code) > 40 or not code.isascii() or not any(c.isdigit() for c in code)
                                              or any(not (c.isalnum() or c in "-./") for c in code)))):
                            messagebox.showwarning("PDF aday aramas\u0131", "K\u0131sa ifade ve varsa ge\u00e7erli belge kodu yaz.",
                                                   parent=dialog)
                            return False
                        return True

                    def apply(dialog):
                        first, second, code = (entry.get().strip() for entry in dialog.entries)
                        dialog.result = (tuple(t for t in (first, second) if t), (code,) if code else ())

                chosen = PassageOptions(self.frame, "PDF aday aramas\u0131 (yerel)").result
                if chosen is not None and search_pdf_passages(path, chosen[0], required=chosen[1]) and draft:
                    self.offer_text_query_draft(None)

            self.pdf_passage_search = ttk.Button(documents, text="PDF aday ara", command=choose_pdf_passages, state="disabled")
            self.pdf_passage_search.pack(side="left", padx=(0, 6))
        if search_selected_pdf is not None and read_selected_file is not None:
            from tkinter import simpledialog

            def choose_pdf_search(submit=search_selected_pdf):
                path = filedialog.askopenfilename(parent=self.frame, title="Aranacak PDF'yi se\u00e7",
                                                 filetypes=[("PDF", "*.pdf")])
                if path:
                    query = simpledialog.askstring("PDF'de metin ara", "Aranacak metin:", parent=self.frame)
                    if query and query.strip():
                        submit(path, query)

            self.pdf_search = ttk.Button(documents, text="PDF'de metin ara", command=choose_pdf_search)
            self.pdf_search.pack(side="left", padx=(0, 6))
            self.pdf_search.state(["disabled"])
            if full_search_selected_pdf is not None and stop_full_pdf_search is not None:
                self.pdf_full_search = ttk.Button(
                    documents, text="PDF tam tarama (OCR)",
                    command=lambda: choose_pdf_search(full_search_selected_pdf))
                self.pdf_full_search.pack(side="left", padx=(0, 6))
                self.pdf_full_search.state(["disabled"])
                self.pdf_full_stop = ttk.Button(
                    documents, text="Taramayı durdur", command=stop_full_pdf_search)
                self.pdf_full_stop.pack(side="left", padx=(0, 6))
                self.pdf_full_stop.state(["disabled"])

    def _build_reports(self, documents, csv_report, csv_compare, csv_combine, workbook_compare):
        from tkinter import ttk

        self.csv_report = self.csv_compare = self.csv_combine = self.workbook_compare = None
        if any(handler is not None for handler in (csv_report, csv_compare, csv_combine, workbook_compare)):
            from tkinter import filedialog, simpledialog

            def report_button(title, submit, prompts=(), *, extension="csv"):
                def choose():
                    label = extension.upper()
                    paths = filedialog.askopenfilenames(parent=self.frame, title=f"2-8 {label} dosyası seç",
                                                        filetypes=[(label, "*." + extension)])
                    if not paths:
                        return
                    values = []
                    for prompt in prompts:
                        value = simpledialog.askstring(title, prompt, parent=self.frame)
                        if value is None:
                            return
                        values.append(value)
                    submit(tuple(paths), *values)

                button = ttk.Button(documents, text=title, command=choose, state="disabled")
                button.pack(side="left", padx=(0, 6))
                return button

            if csv_report is not None:
                self.csv_report = report_button("CSV raporu", csv_report, ("Grup sütununun tam adı:",
                                                                           "Toplanacak sütunun tam adı:"))
            comparison_prompts = ("Eşleştirme sütununun tam adı:", "Karşılaştırılacak sütunun tam adı:")
            if csv_compare is not None:
                self.csv_compare = report_button("CSV karşılaştır", csv_compare, comparison_prompts)
            if csv_combine is not None:
                self.csv_combine = report_button("CSV birleştir", csv_combine)
            if workbook_compare is not None:
                self.workbook_compare = report_button("Excel karşılaştır", workbook_compare,
                    ("Çalışma sayfasının tam adı:", *comparison_prompts), extension="xlsx")

    def _build_revision_comparison(self, documents, compare_revisions, pdf_revision_overview):
        from tkinter import ttk

        self.revision_compare = None
        if compare_revisions is not None:
            from tkinter import filedialog, simpledialog

            def choose_revisions():
                formats = [("PDF", "*.pdf"), ("Word", "*.docx")]
                old = filedialog.askopenfilename(parent=self.frame, title="Eski belgeyi se\u00e7", filetypes=formats)
                if not old:
                    return
                new = filedialog.askopenfilename(parent=self.frame, title="Yeni belgeyi se\u00e7", filetypes=formats)
                if not new:
                    return
                suffixes = (Path(old).suffix.casefold(), Path(new).suffix.casefold())
                word_pair = suffixes == (".docx", ".docx")
                pdf_pair = pdf_revision_overview and suffixes == (".pdf", ".pdf")
                if word_pair:
                    prompt = "Maddeyi yaz veya Word \u00f6nizlemesindeki farklar i\u00e7in bo\u015f b\u0131rak."
                elif pdf_pair:
                    prompt = "Maddeyi yaz veya PDF metin farklar\u0131 i\u00e7in bo\u015f b\u0131rak."
                else:
                    prompt = "Her iki belgede aranan maddeyi veya ba\u015fl\u0131\u011f\u0131 yaz."
                focus = simpledialog.askstring("Belge s\u00fcr\u00fcmlerini kar\u015f\u0131la\u015ft\u0131r", prompt, parent=self.frame)
                if focus is not None and (word_pair or pdf_pair or focus.strip()):
                    compare_revisions(old, new, focus)

            self.revision_compare = ttk.Button(documents, text="Belge s\u00fcr\u00fcmlerini kar\u015f\u0131la\u015ft\u0131r",
                                               command=choose_revisions, state="disabled")
            self.revision_compare.pack(side="left", padx=(0, 6))

    def _choose_pdf_export_options(self, source_suffix, structured_patterns, pdf_docx_export,
                                   pdf_table_export, pdf_png_export):
        from tkinter import messagebox, simpledialog

        pdf_docx = False
        if pdf_docx_export and source_suffix == ".pdf":
            choices = ("DOCX",) + (("XLSX",) if pdf_table_export else ()) + (
                ("PNG",) if pdf_png_export else ()) + (("TXT",) if '*.pdf' in structured_patterns.split() else ())
            if len(choices) == 1:
                output_format = "DOCX"
            else:
                output_format = simpledialog.askstring(
                    "PDF d\u00f6n\u00fc\u015ft\u00fcr", "Bi\u00e7imi se\u00e7: " + " / ".join(choices),
                    parent=self.frame,
                )
                if output_format is None or output_format.strip().upper() not in choices:
                    return
                output_format = output_format.strip().upper()
            pdf_docx = output_format == "DOCX"
        else:
            output_format = None
        pdf_table = None
        if not pdf_docx and pdf_table_export and source_suffix == ".pdf":
            export_table = (output_format == "XLSX" if output_format is not None else
                            True if '*.pdf' not in structured_patterns.split() and not pdf_png_export else
                            messagebox.askyesnocancel("PDF tablosu", "Excel i\u00e7in Evet, di\u011fer bi\u00e7imler i\u00e7in Hay\u0131r.",
                                                      parent=self.frame))
            if export_table is None:
                return
            if export_table:
                from .document_conversion import PDF_TABLE_MAX_PAGE
                page = simpledialog.askinteger("PDF sayfas\u0131", f"Sayfa (1-{PDF_TABLE_MAX_PAGE}):",
                                               minvalue=1, maxvalue=PDF_TABLE_MAX_PAGE,
                                               parent=self.frame)
                if page is None:
                    return
                table = simpledialog.askinteger("PDF tablosu", "Tablo s\u0131ras\u0131 (yukar\u0131dan a\u015fa\u011f\u0131ya, 1-16):",
                                                minvalue=1, maxvalue=16, parent=self.frame)
                if table is None:
                    return
                pdf_table = (page, table)
        png_page = None
        if not pdf_docx and pdf_table is None and pdf_png_export and source_suffix == ".pdf":
            png = output_format == "PNG" if output_format is not None else messagebox.askyesnocancel(
                "PDF d\u00f6n\u00fc\u015ft\u00fcr", "PNG g\u00f6rsel i\u00e7in Evet, TXT metin i\u00e7in Hay\u0131r.",
                parent=self.frame,
            )
            if png is None:
                return
            if png:
                png_page = simpledialog.askinteger(
                    "PNG sayfas\u0131", "Hangi sayfa? (1-100)", minvalue=1, maxvalue=100, parent=self.frame,
                )
                if png_page is None:
                    return
        return pdf_docx, pdf_table, png_page

    def _build_document_export(self, documents, structured_patterns, structured_export, worksheet_csv_export,
                               pdf_png_export, image_pdf_export, office_pdf_suffixes, pdf_table_export,
                               pdf_docx_export, select_document_export, save_document_export):
        from tkinter import ttk

        self.document_export = None
        if select_document_export is not None and save_document_export is not None:
            from tkinter import filedialog, messagebox, simpledialog

            def choose_export():
                pattern = ('*.csv ' + structured_patterns).rstrip() if structured_export else '*.csv'
                if image_pdf_export:
                    pattern += ' *.png *.jpg *.jpeg'
                for suffix in office_pdf_suffixes:
                    if '*' + suffix not in pattern.split():
                        pattern += ' *' + suffix
                if (pdf_table_export or pdf_docx_export) and '*.pdf' not in pattern.split():
                    pattern += ' *.pdf'
                if worksheet_csv_export and '*.xlsx' not in pattern.split():
                    pattern += ' *.xlsx'
                source_path = filedialog.askopenfilename(parent=self.frame, title="Dönüştürülecek belgeyi seç",
                                                         filetypes=[("Belgeler", pattern)])
                if not source_path:
                    return
                source_suffix = Path(source_path).suffix.casefold()
                office_pdf = False
                if source_suffix in office_pdf_suffixes:
                    has_other = ('*' + source_suffix in structured_patterns.split()
                                 or (worksheet_csv_export and source_suffix == ".xlsx"))
                    if has_other:
                        office_pdf = messagebox.askyesnocancel(
                            "Belgeyi d\u00f6n\u00fc\u015ft\u00fcr", "PDF i\u00e7in Evet, di\u011fer bi\u00e7imler i\u00e7in Hay\u0131r.",
                            parent=self.frame,
                        )
                        if office_pdf is None:
                            return
                    else:
                        office_pdf = True
                sheet = None
                if not office_pdf and worksheet_csv_export and source_suffix == ".xlsx":
                    sheet = simpledialog.askstring(
                        "Excel dönüştür", "CSV için sayfanın tam adı; TXT için boş bırak:", parent=self.frame,
                    )
                    if sheet is None:
                        return
                pdf_options = self._choose_pdf_export_options(
                    source_suffix, structured_patterns, pdf_docx_export, pdf_table_export, pdf_png_export)
                if pdf_options is None:
                    return
                pdf_docx, pdf_table, png_page = pdf_options
                if pdf_docx:
                    choice = select_document_export(source_path, pdf_docx=True)
                elif pdf_table is not None:
                    choice = select_document_export(source_path, pdf_table=pdf_table)
                elif office_pdf:
                    choice = select_document_export(source_path, office_pdf=True)
                elif png_page is not None:
                    choice = select_document_export(source_path, png_page=png_page)
                elif sheet:
                    choice = select_document_export(source_path, sheet=sheet)
                else:
                    choice = select_document_export(source_path)
                if choice is None:
                    return
                source, suffix = choice
                target = filedialog.asksaveasfilename(
                    parent=self.frame, title=f"Yeni {suffix.upper()[1:]} dosyasına dönüştür",
                    defaultextension=suffix, filetypes=[(suffix.upper()[1:], "*" + suffix)],
                    confirmoverwrite=False,
                )
                if target:
                    save_document_export(source, target)

            self.document_export = ttk.Button(documents, text="Belgeyi dönüştür", command=choose_export)
            self.document_export.pack(side="left", padx=(0, 6))
            self.document_export.state(["disabled"])

    def _build_report_save(self, documents, csv_save):
        from tkinter import ttk

        self.csv_save = None
        self._csv_save_available = False
        if csv_save is not None:
            from tkinter import filedialog

            def choose_csv_output():
                path = filedialog.asksaveasfilename(parent=self.frame, title="Raporu yeni dosyaya kaydet",
                                                     defaultextension=".json", filetypes=[("JSON", "*.json")],
                                                     confirmoverwrite=False)
                if path:
                    csv_save(path)

            self.csv_save = ttk.Button(documents, text="Raporu kaydet", command=choose_csv_output)
            self.csv_save.pack(side="left", padx=(0, 6))
            self.csv_save.state(["disabled"])

    def _build_relocation(self, documents, select_rename_file, rename_selected_file, select_move_file,
                          select_move_destination, move_selected_file, undo_move, quarantine_selected_file):
        from tkinter import ttk

        relocation_patterns = " ".join("*" + suffix for suffix in sorted(RELOCATION_SUFFIXES))
        self.rename_file = None
        if select_rename_file is not None and rename_selected_file is not None:
            from tkinter import filedialog, simpledialog

            def choose_rename():
                path = filedialog.askopenfilename(parent=self.frame, title="Yeniden adlandırılacak belgeyi seç",
                                                  filetypes=[("Belgeler", relocation_patterns)])
                if not path:
                    return
                selected = select_rename_file(path)
                if selected is None:
                    return
                new_name = simpledialog.askstring("Dosyayı yeniden adlandır",
                    f"{selected.path.name} → aynı klasörde yeni ad (uzantıyı koru):",
                    parent=self.frame, initialvalue=selected.path.name)
                rename_selected_file(selected, new_name)

            self.rename_file = ttk.Button(documents, text="Yeniden adlandır", command=choose_rename)
            self.rename_file.pack(side="left", padx=(0, 6))
            self.rename_file.state(["disabled"])
        self.move_file = self.undo_move = self.quarantine_file = None
        self._move_undo_available = False
        if all(callback is not None for callback in (
                select_move_file, select_move_destination, move_selected_file, undo_move)):
            from tkinter import filedialog, messagebox

            def choose_relocation(submit, *, title, destination_title, explanation=""):
                path = filedialog.askopenfilename(parent=self.frame, title=title,
                                                  filetypes=[("Belgeler", relocation_patterns)])
                source = select_move_file(path) if path else None
                if source is None:
                    return
                path = filedialog.askdirectory(parent=self.frame, title=destination_title, mustexist=True)
                folder = select_move_destination(source, path) if path else None
                if folder is not None and messagebox.askokcancel(
                        title, f"{source.path}\n→ {folder.path / source.path.name}{explanation}", parent=self.frame):
                    submit(source, folder)
                else:
                    submit(source, None)

            relocation = ttk.Frame(self.frame)
            relocation.grid(row=10, column=0, sticky="w", pady=(4, 0))
            self.move_file = ttk.Button(
                relocation, text="Belge taşı", state="disabled",
                command=lambda: choose_relocation(
                    move_selected_file, title="Taşınacak belgeyi seç", destination_title="Hedef klasörü seç"))
            self.move_file.pack(side="left", padx=(0, 6))
            if quarantine_selected_file is not None:
                self.quarantine_file = ttk.Button(
                    relocation, text="Belgeyi ayır (silmeden)", state="disabled",
                    command=lambda: choose_relocation(
                        quarantine_selected_file, title="Ayrılacak belgeyi seç",
                        destination_title="Ayırma klasörünü seç",
                        explanation="\nDosya silinmez. Son işlem bu oturumda geri alınabilir."))
                self.quarantine_file.pack(side="left", padx=(0, 6))
            self.undo_move = ttk.Button(relocation, text="Son dosya işlemini geri al", command=undo_move, state="disabled")
            self.undo_move.pack(side="left")

    def _build_local_sources(self, documents, preview_last_output, attach_text_file, clear_text_attachment,
                             watch_selected_folder):
        from tkinter import ttk

        self.last_output = None
        self._last_output_available = False
        if preview_last_output is not None:
            self.last_output = ttk.Button(documents, text="Son çıktıyı oku", command=preview_last_output)
            self.last_output.pack(side="left", padx=(0, 6))
            self.last_output.state(["disabled"])
        self.attachment = None
        self._has_text_attachment = False
        if attach_text_file is not None and clear_text_attachment is not None:
            from tkinter import filedialog

            def toggle_attachment():
                if self._has_text_attachment:
                    clear_text_attachment()
                    return
                path = filedialog.askopenfilename(
                    parent=self.frame, title="Sonraki yazılı isteğe yerel metin ekle",
                    filetypes=[("Metin dosyaları", "*.txt *.md *.csv")],
                )
                if path:
                    attach_text_file(path)

            self.attachment = ttk.Button(documents, text="İsteğe metin ekle", command=toggle_attachment,
                                         state="disabled")
            self.attachment.pack(side="left", padx=(0, 6))
        self.watch_folder = None
        if watch_selected_folder is not None:
            from tkinter import filedialog

            def choose_watch_folder():
                path = filedialog.askdirectory(parent=self.frame, title="Bir kez izlenecek klasörü seç", mustexist=True)
                if path:
                    watch_selected_folder(path)

            self.watch_folder = ttk.Button(documents, text="Klasörü bir kez izle", command=choose_watch_folder,
                                          state="disabled")
            self.watch_folder.pack(side="left", padx=(0, 6))

    def _build_folder_inventory(self, documents, list_selected_folder):
        import tkinter as tk
        from tkinter import ttk

        search_inventory = None
        self.selected_folder = None
        if list_selected_folder is not None:
            from tkinter import filedialog

            def choose_folder():
                path = filedialog.askdirectory(parent=self.frame, title="Envanteri çıkarılacak klasörü seç", mustexist=True)
                if path:
                    list_selected_folder(path)

            self.selected_folder = ttk.Button(documents, text="Klasörü listele", command=choose_folder)
            self.selected_folder.pack(side="left", padx=(0, 6))
            self.selected_folder.state(["disabled"])
            search_inventory = ttk.Frame(self.frame)
            search_inventory.grid(row=9, column=0, sticky="w", pady=(4, 0))
            ttk.Label(search_inventory, text="Dosya adı ara").pack(side="left", padx=(0, 6))
            self.inventory_query = tk.StringVar(master=self.frame)
            self.inventory_search = ttk.Entry(search_inventory, width=19, textvariable=self.inventory_query,
                                              state="disabled")
            self.inventory_search.pack(side="left", padx=(0, 6))
            self.inventory_choice = ttk.Combobox(search_inventory, width=26, state="disabled")
            self.inventory_choice.pack(side="left", padx=(0, 6))
            self.inventory_choice.bind("<<ComboboxSelected>>", lambda _: self._sync_inventory_controls())
            self.inventory_open = ttk.Button(search_inventory, text="Seçileni oku", state="disabled")
            self.inventory_open.pack(side="left", padx=(0, 6))
            self.inventory_count = ttk.Label(search_inventory)
            self.inventory_count.pack(side="left")
            self.inventory_query.trace_add("write", lambda *_: self._filter_inventory())
        return search_inventory

    def _build_folder_search(self, search_inventory, search_folder_content, folder_pdf_search, folder_word_search,
                             folder_pdf_index, draft_text_query, search_pdf_passages):
        from tkinter import filedialog, ttk

        self.content_search = self.text_query_draft_button = self.english_pdf_draft_button = None
        self._text_query_draft = ()
        if search_folder_content is not None and self.selected_folder is not None:
            def choose_content_search():
                path = filedialog.askdirectory(parent=self.frame, title="İçeriği yerelde aranacak klasörü seç",
                                               mustexist=True)
                if not path:
                    return
                options = choose_folder_search_options(
                    self.frame, pdf=folder_pdf_search, phrases=self._text_query_draft, word=folder_word_search,
                    **({"pdf_index": False} if not folder_pdf_index else {}))
                if options is not None:
                    query, filters = options
                    if search_folder_content(path, query, **filters):
                        self.offer_text_query_draft(None)

            self.content_search = ttk.Button(search_inventory, text="Dosya içeriği ara",
                                             command=choose_content_search, state="disabled")
            self.content_search.pack(side="left", padx=6)
            if (folder_pdf_search or folder_word_search) and draft_text_query is not None:
                from tkinter import messagebox, simpledialog

                def ask_document_draft(*, english_passages=False):
                    text = simpledialog.askstring(
                        "Belge arama s\u00f6z\u00fc \u00f6ner (Gemini)",
                        "Yaln\u0131zca buraya yazd\u0131\u011f\u0131n soru Gemini\u2019ye g\u00f6nderilir. "
                        "Klas\u00f6r ve belge g\u00f6nderilmez. \u00d6zel bilgi yazma.",
                        parent=self.frame)
                    if text and text.strip():
                        options = {"english_passages": True} if english_passages else {}
                        if draft_text_query(text, **options):
                            self.offer_text_query_draft(None)
                        else:
                            messagebox.showwarning("Belge arama s\u00f6z\u00fc", "K\u0131sa ve gizli bilgi i\u00e7ermeyen bir soru yaz.",
                                                   parent=self.frame)

                draft_controls = ttk.Frame(self.frame)
                draft_controls.grid(row=11, column=0, sticky="w", pady=(4, 0))
                self.text_query_draft_button = ttk.Button(
                    draft_controls, text="Belge arama s\u00f6z\u00fc \u00f6ner (Gemini)", command=ask_document_draft, state="disabled")
                self.text_query_draft_button.pack(side="left", padx=(0, 6))
                if search_pdf_passages is not None:
                    self.english_pdf_draft_button = ttk.Button(
                        draft_controls, text="\u0130ngilizce PDF arama tasla\u011f\u0131 (Gemini)", state="disabled",
                        command=lambda: ask_document_draft(english_passages=True))
                    self.english_pdf_draft_button.pack(side="left")

    def _send(self, event=None):
        if self.binding.snapshot is None:
            return 'break'
        text = self.entry.get()
        if text.strip() and self._submit(text) is True:
            self.entry.delete(0, 'end')
        return 'break'

    def _search_name(self):
        from .windows_worker import FOREGROUND_SELECT

        self._target_name(FOREGROUND_SELECT, "Dosya Gezgini", "Arama sonucunda görünen adı tam olarak gir:")

    def _menu_name(self):
        from .windows_worker import MENU_EXPAND

        self._target_name(MENU_EXPAND, "Menüyü aç", "Açılacak menünün görünen adını tam olarak gir:")

    def _visible_text(self):
        self._target_name(FIND_VISIBLE_TEXT, "Ekranda metin bul",
                          "Aranacak görünür satırı tam gir. Yalnızca seçtiğin pencere yerelde okunur.")

    def _target_name(self, operation, title, prompt):
        from tkinter import simpledialog

        label = simpledialog.askstring(title, prompt, parent=self.frame)
        if label:
            self._inspect_target(operation, label)

    def _form_fields(self):
        from tkinter import simpledialog, ttk
        from .windows_worker import FOREGROUND_FORM

        class Fields(simpledialog.Dialog):
            def body(self, parent):
                self.entries = []
                for row, label in enumerate(("İlk alanın etiketi", "Yazılacak metin",
                                             "İkinci alanın etiketi", "Yazılacak metin")):
                    ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=6, pady=4)
                    entry = ttk.Entry(parent, width=32)
                    entry.grid(row=row, column=1, padx=6, pady=4)
                    self.entries.append(entry)
                self.error = ttk.Label(parent, text="")
                self.error.grid(row=4, column=0, columnspan=2, sticky="w", padx=6)
                return self.entries[0]

            def validate(self):
                first, first_text, second, second_text = (entry.get() for entry in self.entries)
                if (first == second or any(not name.strip() or len(name) > 256 or not name.isprintable()
                                          for name in (first, second))
                        or any(not value or len(value) > 512 or not value.isprintable()
                               for value in (first_text, second_text))):
                    self.error.configure(text="İki farklı etiket ve her alan için bir satır metin gir.")
                    return False
                self.result = ((first, second), (first_text, second_text))
                return True

        dialog = Fields(self.frame, title="İki alan doldur")
        if dialog.result is not None:
            self._inspect_target(FOREGROUND_FORM, *dialog.result)

    def offer_target(self, preview, *, cancellable):
        self._target_pending = bool(preview)
        self.target_preview.configure(text=preview)
        snap = self.binding.snapshot
        confirmable = self._target_pending and snap is not None and request_available(snap)
        self.target_confirm.state(["!disabled"] if confirmable else ["disabled"])
        self.target_cancel.state(["!disabled"] if cancellable else ["disabled"])

    def _save_entry(self, text=None):
        snapshot = self.binding.snapshot
        if text is None:
            text = self.entry.get()
        if snapshot is None or not request_available(snapshot) or not text.strip() or len(text) > 512:
            return
        target = choose_new_text_path(self.frame, "Giri\u015fteki metni yeni dosyaya kaydet")
        if target:
            self._save_new_text(target, text)

    def offer_saved_text(self, available: bool, *, verify_only=False):
        self._saved_text_available = available
        snap = self.binding.snapshot
        if self.saved_notepad is not None:
            self.saved_notepad.configure(text="Açılanı doğrula" if verify_only else "Kaydedileni aç")
            enabled = available and snap is not None and request_available(snap)
            self.saved_notepad.state(['!disabled'] if enabled else ['disabled'])

    def offer_text_attachment(self, attached):
        self._has_text_attachment = attached
        if self.attachment is not None:
            self.attachment.configure(text="Eki kaldır" if attached else "İsteğe metin ekle")

    def offer_csv_save(self, available):
        self._csv_save_available = bool(available)
        if self.csv_save is not None:
            current = self.binding.snapshot
            self.csv_save.state(["!disabled"] if available and current is not None
                                and request_available(current) else ["disabled"])

    def offer_last_output(self, available):
        self._last_output_available = available
        snapshot = self.binding.snapshot
        if self.last_output is not None:
            enabled = available and snapshot is not None and request_available(snapshot)
            self.last_output.state(["!disabled"] if enabled else ["disabled"])

    def offer_workbook_draft(self, draft):
        self._workbook_draft = draft

    def offer_text_query_draft(self, draft):
        self._text_query_draft = draft or ()
        if self.workbook_folder_search is not None:
            self.workbook_folder_search.configure(text="Excel taslağını incele" if draft else "Klasörde Excel ara")

    def offer_inventory_files(self, labels, preview_supported, submit):
        if self.selected_folder is None:
            return
        self._inventory_names = labels
        self._inventory_supported = preview_supported

        def open_row():
            index = self._selected_inventory_row()
            if index is not None and preview_supported[index]:
                submit(index)

        self.inventory_open.configure(command=open_row)
        self.inventory_query.set("")

    def _filter_inventory(self):
        matches = inventory_matches(self._inventory_names, self.inventory_query.get())
        self._inventory_rows = tuple(index for index, _ in matches)
        self.inventory_count.configure(text=f"{len(matches)} eşleşme" if self._inventory_names else "")
        self.inventory_choice.set("")
        self.inventory_choice.configure(values=tuple(
            f"{index + 1}. {name}" for index, name in matches))
        self._sync_inventory_controls()

    def _selected_inventory_row(self):
        selected = self.inventory_choice.current()
        return self._inventory_rows[selected] if 0 <= selected < len(self._inventory_rows) else None

    def _sync_inventory_controls(self):
        snapshot = self.binding.snapshot
        ready = snapshot is not None and request_available(snapshot)
        self.inventory_search.state(["!disabled"] if ready and self._inventory_names else ["disabled"])
        self.inventory_choice.state(["!disabled", "readonly"] if ready and self._inventory_rows else ["disabled"])
        index = self._selected_inventory_row()
        can_open = ready and index is not None and self._inventory_supported[index]
        self.inventory_open.state(["!disabled"] if can_open else ["disabled"])

    def offer_calculator_result(self, text):
        # Keep independently acquired local data out of the conversational input.
        self._local_result = text
        self.calculator_preview.configure(text="" if text is None else text)

    def _dispatch(self, control: Control):
        snap = self.binding.snapshot
        if snap is not None and control_available(snap, control):
            self._control(control)

    def _capture(self):
        snap = self.binding.snapshot
        if snap is not None:
            self._dispatch(Control.END_CAPTURE if snap.capture_open else Control.BEGIN_CAPTURE)

    def _mute(self):
        snap = self.binding.snapshot
        if snap is not None:
            self._dispatch(Control.UNMUTE if snap.muted else Control.MUTE)

    def offer_move_undo(self, available):
        self._move_undo_available = available
        if self.undo_move is not None:
            snapshot = self.binding.snapshot
            enabled = available and snapshot is not None and request_available(snapshot)
            self.undo_move.state(["!disabled"] if enabled else ["disabled"])

    def render(self, snapshot: Snapshot) -> bool:
        previous = self.binding.snapshot
        if not self.binding.accept(snapshot):
            return False
        self.status.configure(text=status_text(snapshot))
        if previous is None or previous.messages != snapshot.messages:
            self.history.configure(state='normal')
            self.history.delete('1.0', 'end')
            for message in snapshot.messages:
                self.history.insert('end', message.speaker.value + '\n', 'name')
                self.history.insert('end', message.text + '\n\n')
            self.history.configure(state='disabled')
            self.history.see('end')
        self.entry.state(['!disabled'])
        availability = ['!disabled'] if request_available(snapshot) else ['disabled']
        self.send.state(availability)
        if self.target is not None:
            self.target.state(availability)
            self.target_menu.state(availability)
            self.target_form.state(availability)
            self.target_read.state(availability)
            self.target_confirm.state(availability if self._target_pending else ["disabled"])
        if self.save_text is not None:
            self.save_text.state(availability)
        if self.notepad is not None:
            self.notepad.state(availability)
        if self.saved_notepad is not None:
            self.saved_notepad.state(availability if self._saved_text_available else ['disabled'])
        if self.selected_file is not None:
            self.selected_file.state(availability)
        if self.document_summary is not None:
            self.document_summary.state(availability)
        if self.pdf_text_range is not None:
            self.pdf_text_range.state(availability)
        if self.workbook_search is not None:
            self.workbook_search.state(availability)
            self.workbook_folder_search.state(availability)
        if self.workbook_draft_button is not None:
            self.workbook_draft_button.state(availability)
        if self.text_query_draft_button is not None:
            self.text_query_draft_button.state(availability)
        if self.pdf_passage_search is not None:
            self.pdf_passage_search.state(availability)
        if self.english_pdf_draft_button is not None:
            self.english_pdf_draft_button.state(availability)
        if self.pdf_search is not None:
            self.pdf_search.state(availability)
        if self.pdf_full_search is not None:
            self.pdf_full_search.state(availability)
        if self.rename_file is not None:
            self.rename_file.state(availability)
        if self.move_file is not None:
            self.move_file.state(availability)
            self.undo_move.state(availability if self._move_undo_available else ["disabled"])
        if self.quarantine_file is not None:
            self.quarantine_file.state(availability)
        if self.csv_report is not None:
            self.csv_report.state(availability)
        if self.revision_compare is not None:
            self.revision_compare.state(availability)
        if self.document_export is not None:
            self.document_export.state(availability)
        if self.csv_compare is not None:
            self.csv_compare.state(availability)
        if self.csv_combine is not None:
            self.csv_combine.state(availability)
        if self.workbook_compare is not None:
            self.workbook_compare.state(availability)
        if self.csv_save is not None:
            self.csv_save.state(availability if self._csv_save_available else ["disabled"])
        if self.attachment is not None:
            self.attachment.state(availability)
        if self.last_output is not None:
            self.last_output.state(availability if self._last_output_available else ["disabled"])
        if self.watch_folder is not None:
            self.watch_folder.state(availability)
        if self.content_search is not None:
            self.content_search.state(availability)
        if self.selected_folder is not None:
            self.selected_folder.state(availability)
            self._sync_inventory_controls()
        if self.calculator is not None:
            self.calculator.state(availability)
            self.calculator_save.state(availability if self._local_result is not None else ['disabled'])
        self.capture.configure(text='Konuşmayı bitir' if snapshot.capture_open else 'Konuş')
        self.mute.configure(text='Sesi aç' if snapshot.muted else 'Sesi kapat')
        for button, control in (
                (self.capture, Control.END_CAPTURE if snapshot.capture_open else Control.BEGIN_CAPTURE),
                (self.stop, Control.STOP_SPEECH),
                (self.mute, Control.UNMUTE if snapshot.muted else Control.MUTE)):
            button.state(['!disabled'] if control_available(snapshot, control) else ['disabled'])
        return True
