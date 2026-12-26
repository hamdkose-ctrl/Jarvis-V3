"""Jarvis-owned presentation for one local PDF; nothing is sent to chat."""

from pathlib import Path
from threading import Event

from .pdf_folder import PdfFolderResult
from .pdf_protocol import PDF_HEADING_SCALE, PdfCommand, PdfPreview


class PdfPanel:
    def __init__(self, root, submit, return_to_chat):
        import tkinter as tk
        from tkinter import ttk

        self._submit, self._source, self._pending, self._image = submit, None, None, None
        self._command = None
        self._clause = self._clause_page = self._clause_target = self._clause_hit = self._heading_y = None
        self._rows = self._folder_matches = ()
        self._ocr_rows = False
        self._match_phrase = None
        self.window = ttk.Frame(root)
        self._return_to_chat = return_to_chat
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(4, weight=1)
        controls = ttk.Frame(self.window, padding=8)
        controls.grid(row=0, column=0, sticky="w")
        ttk.Button(controls, text="Sohbete dön", command=self.close).pack(side="left", padx=3)
        ttk.Button(controls, text="PDF seç", command=self.choose).pack(side="left", padx=3)
        self.cancel = ttk.Button(controls, text="İptal", command=self.stop, state="disabled")
        self.cancel.pack(side="left", padx=3)
        self.source_label = ttk.Label(controls, text="Dosya seçilmedi")
        self.source_label.pack(side="left", padx=6)

        fields = ttk.Frame(self.window, padding=8)
        fields.grid(row=1, column=0, sticky="w")
        ttk.Label(fields, text="Sayfalar").pack(side="left")
        self.first = ttk.Entry(fields, width=5)
        self.last = ttk.Entry(fields, width=5)
        for entry in (self.first, self.last):
            entry.insert(0, "1")
            entry.pack(side="left", padx=3)
        ttk.Button(fields, text="Oku", command=self.read).pack(side="left", padx=3)
        self.phrase = ttk.Entry(fields, width=24)
        self.phrase.pack(side="left", padx=(10, 3))
        ttk.Button(fields, text="İfadeyi ara", command=self.find).pack(side="left", padx=3)

        ttk.Button(fields, text="Klas\u00f6rde ara", command=self.find_folder).pack(side="left", padx=3)

        ttk.Button(fields, text="Seçili sayfalarda OCR ara", command=self.find_ocr).pack(side="left", padx=3)

        results = ttk.Frame(self.window, padding=8)
        results.grid(row=2, column=0, sticky="ew")
        results.columnconfigure(0, weight=1)
        self.pages = tk.Listbox(results, height=4, exportselection=False)
        self.pages.grid(row=0, column=0, sticky="ew")
        self.pages.bind("<<ListboxSelect>>", self.show_text)
        self.pages.bind("<Double-Button-1>", self.render_source)
        actions = ttk.Frame(results)
        actions.grid(row=0, column=1, padx=6)
        ttk.Button(actions, text="Kaynak sayfayı göster", command=self.render_source).pack()
        self._clause_nav = ttk.Frame(actions)
        self._clause_previous = ttk.Button(self._clause_nav, text="Önceki", command=lambda: self.clause_page(-1))
        self._clause_next = ttk.Button(self._clause_nav, text="Sonraki", command=lambda: self.clause_page(1))
        for button in (self._clause_previous, self._clause_next):
            button.pack(side="left")

        self.status = ttk.Label(self.window, text="Belge içeriği yalnız bu pencerede gösterilir.",
                                padding=(8, 2), wraplength=590)
        self.status.grid(row=3, column=0, sticky="w")
        body = ttk.Frame(self.window, padding=8)
        body.grid(row=4, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        self.text = tk.Text(body, height=10, width=76, wrap="word", state="disabled", undo=False)
        self.text.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(body, command=self.text.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.text.configure(yscrollcommand=scroll.set)
        self._preview_frame = ttk.Frame(body)
        self._preview_frame.columnconfigure(0, weight=1)
        self._preview_frame.rowconfigure(0, weight=1)
        self.preview = tk.Canvas(self._preview_frame, width=1, height=1, highlightthickness=0)
        self.preview.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(self._preview_frame, command=self.preview.yview)
        horizontal = ttk.Scrollbar(self._preview_frame, orient="horizontal", command=self.preview.xview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        self.preview.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
        self._page_image = self.preview.create_image(0, 0, anchor="nw")
        self.preview.bind("<MouseWheel>", lambda event: self.preview.yview_scroll(-int(event.delta / 120), "units"))

    def stop(self):
        if self._pending is not None:
            self._pending.set()
            self.status.configure(text="PDF işlemi durduruluyor.")

    def close(self):
        self.stop()
        self.window.destroy()
        self._return_to_chat()

    def choose(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(parent=self.window, title="Yerel PDF seç",
                                          initialdir=self._source.path.parent if self._source else Path.cwd(),
                                          filetypes=[("PDF dosyası", "*.pdf")])
        if path and self._start(str(Path(path)), None, None):
            self._source = None
            self.clear_output()
            self.source_label.configure(text="Kaynak doğrulanıyor")

    def _start(self, path, proof, command, *, folder=False):
        if self._pending is not None:
            return False
        stop = Event()
        if not self._submit(path, proof, command, stop, folder=folder):
            self.status.configure(text="Başka bir işlem sürüyor.")
            return False
        self._pending = stop
        self._command = command
        self.cancel.configure(state="normal")
        self.status.configure(text="Yerel PDF işlemi sürüyor.")
        return True

    def _operate(self, command):
        if self._source is None:
            self.status.configure(text="Önce PDF seç.")
        else:
            self._start(str(self._source.path), self._source, command)

    def read(self):
        try:
            command = PdfCommand("read", int(self.first.get()), int(self.last.get()))
        except ValueError:
            self.status.configure(text="Geçerli fiziksel sayfa aralığı gir.")
        else:
            self._operate(command)

    def find(self):
        try:
            command = PdfCommand("find", phrase=self.phrase.get())
        except ValueError:
            self.status.configure(text="Aranacak ifadeyi yaz.")
        else:
            self._operate(command)

    def find_ocr(self):
        try:
            command = PdfCommand("ocr_find", int(self.first.get()), int(self.last.get()), self.phrase.get())
        except ValueError:
            self.status.configure(text="OCR için fiziksel sayfa aralığını ve aranacak ifadeyi gir.")
        else:
            self._operate(command)

    def find_folder(self):
        from tkinter import filedialog
        if self._pending is not None:
            return
        try:
            command = PdfCommand("find", phrase=self.phrase.get())
        except ValueError:
            self.status.configure(text="Aranacak ifadeyi yaz.")
            return
        path = filedialog.askdirectory(parent=self.window, title="PDF aranacak klasör", mustexist=True)
        if path and self._start(str(Path(path)), None, command, folder=True):
            self._source = None
            self.clear_output()
            self.source_label.configure(text=Path(path).name or str(path))

    def render_source(self, event=None):
        indices = self.pages.curselection()
        if indices and self._folder_matches:
            source, number = self._folder_matches[indices[0]]
            self._start(str(source.path), source, PdfCommand("render", number, number))
        elif indices:
            number = self._rows[indices[0]][0]
            self._operate(PdfCommand("render", number, number, self._match_phrase))

    def clause_page(self, delta):
        if self._clause is None or self._clause_page is None or self._source is None or delta not in (-1, 1):
            return
        _, first, last = self._clause
        page = self._clause_page + delta
        if first <= page <= last:
            phrase = self._match_phrase if page == self._clause_hit else None
            if self._start(str(self._source.path), self._source, PdfCommand("render", page, page, phrase)):
                self._clause_target = page

    def _clause_status(self, value):
        if self._clause_target != value.page:
            self._clause, self._clause_hit, self._heading_y = value.clause, value.page, value.heading_y
        self._clause_target = None
        self._clause_page = value.page
        if self._clause is None:
            self._clause_nav.pack_forget()
            return ""
        article, first, last = self._clause
        if first != last:
            self._clause_previous.configure(state="normal" if first < value.page else "disabled")
            self._clause_next.configure(state="normal" if value.page < last else "disabled")
            self._clause_nav.pack(pady=(3, 0))
        else:
            self._clause_nav.pack_forget()
        pages = str(first) if first == last else f"{first}–{last}"
        return f" | Madde {article} · kaynak {pages}"

    def show_text(self, event=None):
        indices = self.pages.curselection()
        if indices and self._folder_matches:
            self._hide_preview()
        elif indices:
            number, text = self._rows[indices[0]]
            method = "OCR" if self._ocr_rows else "Metin"
            if self._preview_frame.winfo_manager() == "place":
                self._hide_preview()
                self.status.configure(text=f"{method}: fiziksel sayfa {number}")
            label = f"OCR · Fiziksel sayfa {number}" if self._ocr_rows else f"Fiziksel sayfa {number}"
            self._set_text(f"{label}\n\n{text}" if text else
                           f"Fiziksel sayfa {number}: çıkarılabilir metin yok.")

    def _set_text(self, value):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("end", value)
        self.text.configure(state="disabled")

    def clear_output(self):
        self.pages.delete(0, "end")
        self._rows = self._folder_matches = ()
        self._ocr_rows = False
        self._match_phrase = None
        self._set_text("")
        self._hide_preview()

    def _hide_preview(self):
        self._preview_frame.place_forget()
        self._clause = self._clause_page = self._clause_target = self._clause_hit = self._heading_y = None
        self._clause_nav.pack_forget()
        self.preview.delete("pdf-match")
        self.preview.itemconfigure(self._page_image, image="")
        self._image = None

    def _complete_folder(self, result):
        self._source = None
        self.clear_output()
        self._folder_matches = result.matches
        self.source_label.configure(text=result.path.name or result.path.anchor)
        for source, number in result.matches:
            self.pages.insert("end", f"{source.path.name} | fiziksel sayfa {number}")
        if result.matches:
            self.pages.selection_set(0)
        status = f"{result.scanned} PDF işlendi, {len(result.matches)} eşleşen sayfa."
        if result.issues:
            status += f" Tam okunamayan veya metinsiz: {len(result.issues)} dosya."
        if result.limited:
            status += " Tarama bütçe nedeniyle tamamlanmadı."
        self.status.configure(text=status)
        labels = {"unread": "Okunamadı", "partial": "Kısmi metin", "no_text": "Metinsiz"}
        self._set_text("\n".join(f"{name}: {labels[issue]}" for name, issue in result.issues))

    def complete(self, stop, presentation, problem):
        import tkinter as tk
        if stop is not self._pending or not self.window.winfo_exists():
            return
        self._pending = None
        self.cancel.configure(state="disabled")
        if presentation is None:
            self.clear_output()
            self._source = None
            self.source_label.configure(text="Dosya seçilmedi")
            self.status.configure(text=problem)
            return
        if isinstance(presentation, PdfFolderResult):
            self._complete_folder(presentation)
            return
        source, value = presentation
        if not self._folder_matches:
            self._source = source
            self.source_label.configure(text=source.path.name)
        if value is None:
            self.status.configure(text="PDF seçildi. Sayfa oku veya ifadeyi ara.")
        elif isinstance(value, PdfPreview):
            ppm = f"P6\n{value.width} {value.height}\n255\n".encode("ascii") + value.rgb
            self._image = tk.PhotoImage(master=self.window, data=ppm, format="PPM")
            self.preview.itemconfigure(self._page_image, image=self._image)
            self.preview.configure(scrollregion=(0, 0, value.width, value.height))
            self.preview.delete("pdf-match")
            for box in value.marks:
                self.preview.create_rectangle(*box, fill="#ffd52a", stipple="gray50", outline="#b07900",
                                              tags=("pdf-match",))
            clause_status = self._clause_status(value)
            x, y = value.marks[0][:2] if value.marks else (0, 0)
            if not value.marks and self._heading_y is not None and value.page == self._clause[1]:
                y = self._heading_y * value.height / PDF_HEADING_SCALE
            self._preview_frame.place(relwidth=1, relheight=1)
            self.preview.xview_moveto(max(0, x - 16) / value.width)
            self.preview.yview_moveto(max(0, y - 24) / value.height)
            status = f"Kaynak: fiziksel sayfa {value.page}/{value.page_count}"
            if self._folder_matches:
                status += f" | {source.path.name}"
            if self._command is not None and self._command.phrase is not None:
                status += (" | İlk eşleşme işaretlendi." if value.marks
                           else " | Eşleşmenin görüntüdeki yeri doğrulanamadı.")
            self.status.configure(text=status + clause_status)
        else:
            self._complete_text(value)

    def _complete_text(self, value):
        self.clear_output()
        self._rows = value.pages or value.matches
        kind = self._command.kind if self._command is not None else None
        ocr = self._ocr_rows = kind == "ocr_find"
        self._match_phrase = self._command.phrase if kind == "find" else None
        for number, _ in self._rows:
            self.pages.insert("end", f"Fiziksel sayfa {number}")
        if ocr:
            count = max(0, value.covered_through - self._command.first + 1)
            total = self._command.last - self._command.first + 1
            seen = (f"{len(value.matches)} eşleşen sayfa." if value.matches
                    else "Taranan sayfalarda eşleşme görülmedi.")
            status = f"OCR: {count}/{total} seçili sayfa değerlendirildi. {seen}"
        elif kind == "read":
            status = f"{len(value.pages)} sayfa okundu."
        elif value.matches:
            status = f"{len(value.matches)} eşleşen sayfa."
        else:
            status = "Okunabilen metinde eşleşme yok."
        if value.unread:
            status += f" Okunamayan: {len(value.unread)} sayfa."
        if value.no_text:
            status += f" Metinsiz: {len(value.no_text)} sayfa."
        if not ocr and kind != "read" and value.covered_through < value.page_count:
            status += f" Tarama {value.covered_through}/{value.page_count} sayfada kaldı."
        self.status.configure(text=status)
        if self._rows:
            self.pages.selection_set(0)
            self.show_text()
