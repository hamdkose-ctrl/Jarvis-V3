"""Tk input and presentation for the existing JARVIS session."""

from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from queue import Queue, SimpleQueue
from sqlite3 import Error as SQLiteError
from threading import Event, Lock, RLock, Thread
from typing import Callable
from uuid import uuid4

from .conversation_view import (
    FIND_VISIBLE_TEXT, Activity, Control, ConversationView, Message, Snapshot, Speaker, choose_new_text_path,
)
from .pdf_desktop import PDF_DOCUMENT, DesktopPdfInput
from .pdf_view import PdfPanel
from .request import Request, RequestSource, UIInput
from .datapolicy import contains_secret
from .windows_device import Window
from .windows_worker import (FOREGROUND_FORM, FOREGROUND_SELECT, MENU_EXPAND, OPEN_SAVED_NOTEPAD, READ_CALCULATOR_RESULT,
                             SAVE_NEW_TEXT, WINDOW_ACTIVATE)
from .voice_input import VoiceInputError, capture, open_microphone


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
class DesktopTargetControl:
    request: Request
    source_window: int
    stop: Event = field(repr=False)
    labels: tuple[str, ...] = field(default=(), repr=False)
    texts: tuple[str, ...] = field(default=(), repr=False)
    target: Window | None = None
    binding: str = field(default="", repr=False)


@dataclass(frozen=True, slots=True)
class DesktopResult:
    key: tuple[str, str, str, int]
    text: str = field(repr=False)
    after_render: Callable[[], None] | None = field(default=None, repr=False)
    visible: Callable[[], bool] | None = field(default=None, repr=False)


class DesktopSession:
    def __init__(self, root):
        self.root = root
        self._requests = Queue()
        self._events = SimpleQueue()
        self._after_render = None
        self._refresh_timer = None
        self._messages = deque(maxlen=40)
        self._audio_lock = RLock()
        self._closed = Event()
        self._confirmation_lock = Lock()
        self._confirmation = None
        self._capture_stop = self._capture_ready = self._capture_thread = None
        self._capture_priority = None
        self._busy = False
        self._status = ""
        self._working = False
        self._audio_busy = False
        self._revision = 0
        self._previous = None
        self._saved_text = None
        self._saved_open_requested = False
        self._document_ticket = None
        self._pdf_panel = self._pdf_stop = None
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
        self._events.put(("ready", (text_origin, voice_origin, output, mic)))
        for item in history:
            if isinstance(item, DesktopResult):
                self._events.put(("result", item))
            else:
                self._events.put(("history", item))

    def requests(self):
        while not self._closed.is_set():
            request = self._requests.get()
            if request is None or self._closed.is_set():
                return
            yield request

    def reply(self, response, spoken, *, result=None):
        self._events.put(("reply", response if result is None else result))
        with self._audio_lock:
            if spoken is not None and self._output is not None and not self._closed.is_set():
                self._output.speak(spoken)

    def set_muted(self, value):
        with self._audio_lock:
            if self._output is not None:
                self._output.set_muted(value)

    def result(self, result):
        # Background completion never releases a foreground request.
        self._events.put(("result", result))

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
        self._requests.put(request)
        return True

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

    def _open_pdf(self):
        if self._closed.is_set() or self._busy:
            return False
        if self._pdf_panel is None or not self._pdf_panel.window.winfo_exists():
            self._pdf_panel = PdfPanel(self.root, self._submit_pdf,
                                       lambda: self.view.frame.pack(fill="both", expand=True))
            self.view.frame.pack_forget()
            self._pdf_panel.window.pack(fill="both", expand=True)
        return True

    def _submit_pdf(self, path, expected, command, stop, *, folder=False):
        if not self._submit_control(PDF_DOCUMENT, lambda request: DesktopPdfInput(
                request, path, expected, command, stop, folder=folder)):
            return False
        self._pdf_stop = stop
        return True

    def pdf_result(self, stop, presentation, problem):
        self._events.put(("pdf_result", (stop, presentation, problem)))

    def _return_to_notepad(self):
        return self._submit_control(WINDOW_ACTIVATE, lambda request: DesktopWindowReturn(
            request, int(self.root.wm_frame(), 0)))

    def _read_calculator_result(self):
        return self._submit_control(READ_CALCULATOR_RESULT, DesktopCalculatorRead)

    def calculator_result(self, result):
        self._events.put(("calculator_result", result))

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

    def saved_text(self, path, text, identity, *, verify_only=False, ticket=None):
        self._events.put(("saved_text", ((path, text, identity), verify_only, ticket)))

    def _offer_saved_text(self, saved, *, verify_only=False, ticket=None):
        with self._confirmation_lock:
            if verify_only and (ticket is None or self._document_ticket is not ticket):
                return
            self._document_ticket = None
            self._saved_text = saved
            self._saved_open_requested = verify_only
        if self.view is not None:
            self.view.offer_saved_text(saved is not None, verify_only=verify_only)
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
        if self._pdf_stop is not None:
            self._pdf_stop.set()
        self._closed.set()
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
            self._text_origin, self._voice_origin, self._output, self._microphone = value
            self.view = ConversationView(
                self.root, profile_id=self._text_origin.profile_id, session_id=self._text_origin.session_id,
                submit=self._submit, control=self._control, return_to_notepad=self._return_to_notepad,
                save_new_text=self._save_new_text, read_calculator_result=self._read_calculator_result,
                open_saved_notepad=self._open_saved_notepad,
                inspect_target=self._inspect_target, confirm_target=self._confirm_target,
                cancel_target=self._cancel_target, open_pdf=self._open_pdf,
            )
            self.view.frame.pack(fill="both", expand=True)
        elif code == "history":
            if value.request.text:
                self._messages.append(Message(Speaker.USER, value.request.text))
            if value.reply:
                self._messages.append(Message(Speaker.JARVIS, value.reply))
        elif code == "clear_saved_text":
            with self._confirmation_lock:
                current = self._document_ticket is value
            if current and not self._closed.is_set() and self.view is not None:
                self.view.offer_saved_text(False, verify_only=False)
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
        elif code == "pdf_result":
            stop, presentation, problem = value
            if stop is self._pdf_stop:
                self._pdf_stop = None
                self._busy = False
                if self._pdf_panel is not None and not self._closed.is_set():
                    self._pdf_panel.complete(stop, presentation, problem)
        elif code == "calculator_result":
            self._busy = False
            if not self._closed.is_set() and self.view is not None:
                self.view.offer_calculator_result(value)
                self._status = ("Hesap Makinesi sonucu do\u011frulanamad\u0131." if value is None
                                else "Hesap sonucu al\u0131nd\u0131. Hen\u00fcz kaydedilmedi.")
        elif code in ("result", "reply"):
            self._present_message(value)
            if code == "reply":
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

    def _present_message(self, value):
        if not isinstance(value, DesktopResult):
            self._messages.append(Message(Speaker.JARVIS, value))
            return
        if value.key[0] != self._text_origin.profile_id:
            return
        try:
            if value.visible is not None and not value.visible():
                return
        except (OSError, ValueError, SQLiteError):
            self.notice("Teslim bilgisi kaydedilemedi. \u0130\u015flem tekrar y\u00fcr\u00fct\u00fclmeyecek.")
            return
        row = Message(Speaker.JARVIS, value.text, result_key=value.key)
        for index, message in enumerate(self._messages):
            if message.result_key == value.key:
                self._messages[index] = row
                break
        else:
            self._messages.append(row)
        self._after_render = value.after_render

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
                    self._after_render = None
            callback, self._after_render = self._after_render, None
            if callback is not None and not self._closed.is_set():
                try:
                    callback()
                except (OSError, ValueError, SQLiteError):
                    self.notice("Teslim bilgisi kaydedilemedi. \u0130\u015flem tekrar y\u00fcr\u00fct\u00fclmeyecek.")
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
