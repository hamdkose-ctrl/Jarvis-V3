"""Jarvis-owned presentation for one local PDF; nothing is sent to chat."""

from pathlib import Path
from threading import Event

from .pdf_protocol import PdfCommand, PdfPreview


class PdfPanel:
    def __init__(self, root, submit, return_to_chat):
        import tkinter as tk
        from tkinter import ttk

        self._submit, self._source, self._pending, self._image = submit, None, None, None
        self._rows = ()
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

        results = ttk.Frame(self.window, padding=8)
        results.grid(row=2, column=0, sticky="ew")
        results.columnconfigure(0, weight=1)
        self.pages = tk.Listbox(results, height=4, exportselection=False)
        self.pages.grid(row=0, column=0, sticky="ew")
        self.pages.bind("<<ListboxSelect>>", self.show_text)
        self.pages.bind("<Double-Button-1>", self.render_source)
        ttk.Button(results, text="Kaynak sayfayı göster", command=self.render_source).grid(row=0, column=1, padx=6)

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

    def _start(self, path, proof, command):
        if self._pending is not None:
            return False
        stop = Event()
        if not self._submit(path, proof, command, stop):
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

    def render_source(self, event=None):
        indices = self.pages.curselection()
        if indices:
            number = self._rows[indices[0]][0]
            self._operate(PdfCommand("render", number, number))

    def show_text(self, event=None):
        indices = self.pages.curselection()
        if indices:
            number, text = self._rows[indices[0]]
            if self._preview_frame.winfo_ismapped():
                self._hide_preview()
                self.status.configure(text=f"Metin: fiziksel sayfa {number}")
            self._set_text(f"Fiziksel sayfa {number}\n\n{text}" if text else
                           f"Fiziksel sayfa {number}: çıkarılabilir metin yok.")

    def _set_text(self, value):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("end", value)
        self.text.configure(state="disabled")

    def clear_output(self):
        self.pages.delete(0, "end")
        self._rows = ()
        self._set_text("")
        self._hide_preview()

    def _hide_preview(self):
        self._preview_frame.place_forget()
        self.preview.itemconfigure(self._page_image, image="")
        self._image = None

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
        self._source, value = presentation
        self.source_label.configure(text=self._source.path.name)
        if value is None:
            self.status.configure(text="PDF seçildi. Sayfa oku veya ifadeyi ara.")
        elif isinstance(value, PdfPreview):
            ppm = f"P6\n{value.width} {value.height}\n255\n".encode("ascii") + value.rgb
            self._image = tk.PhotoImage(master=self.window, data=ppm, format="PPM")
            self.preview.itemconfigure(self._page_image, image=self._image)
            self.preview.configure(scrollregion=(0, 0, value.width, value.height))
            self.preview.xview_moveto(0)
            self.preview.yview_moveto(0)
            self._preview_frame.place(relwidth=1, relheight=1)
            self.status.configure(text=f"Kaynak: fiziksel sayfa {value.page}/{value.page_count}")
        else:
            self.clear_output()
            self._rows = value.pages or value.matches
            for number, _ in self._rows:
                self.pages.insert("end", f"Fiziksel sayfa {number}")
            is_range = self._command is not None and self._command.kind == "read"
            if is_range:
                status = f"{len(value.pages)} sayfa okundu."
            elif value.matches:
                status = f"{len(value.matches)} eşleşen sayfa."
            else:
                status = "Okunabilen metinde eşleşme yok."
            if value.unread:
                status += f" Okunamayan: {len(value.unread)} sayfa."
            if value.no_text:
                status += f" Metinsiz: {len(value.no_text)} sayfa."
            if not is_range and value.covered_through < value.page_count:
                status += f" Tarama {value.covered_through}/{value.page_count} sayfada kaldı."
            self.status.configure(text=status)
            if self._rows:
                self.pages.selection_set(0)
                self.show_text()
