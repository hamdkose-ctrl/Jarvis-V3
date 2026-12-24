"""Existing desktop command handling, separate from session entry and recording."""

from jarvis.conversation_view import FIND_VISIBLE_TEXT
from jarvis.core import Instruction
from jarvis.decision import ActionProposal, Argument
from jarvis.desktop_session import DesktopCalculatorRead, DesktopNewText, DesktopSavedNotepad, DesktopTargetControl
from jarvis.windows_worker import (
    FOREGROUND_FORM, FOREGROUND_SELECT, MENU_EXPAND, OPEN_SAVED_NOTEPAD,
    READ_CALCULATOR_RESULT, SAVE_NEW_TEXT, WINDOW_ACTIVATE,
)


def handle_desktop_observation(item, *, desktop_control, desktop, device):
    """Handle observations at their original point, before request recording."""
    if desktop_control and type(item) is DesktopTargetControl and item.target is None:
        try:
            operation = item.request.ui.action_id
            selecting = operation == FOREGROUND_SELECT
            observed = device.wait_for_desktop_handoff(
                item.source_window, item.stop, explorer_only=selecting)
            if operation == FIND_VISIBLE_TEXT:
                binding = item.labels[0]
            elif operation == FOREGROUND_FORM:
                binding = "|".join(device.observe_named_form(observed.identity, item.labels))
            else:
                bind = device.observe_search_result if selecting else device.observe_named_menu
                binding = bind(observed.identity, item.labels[0])
        except (OSError, ValueError):
            desktop.target_observed(item.stop)
        else:
            title = " ".join(observed.title.split())[:140] or observed.identity.path.name
            choice = (item.request.ui.action_id, observed.identity, binding, item.texts)
            if operation == FIND_VISIBLE_TEXT:
                preview = "Yerel ekran okuması"
            elif operation == FOREGROUND_FORM:
                fields = "\n".join(f"{label}: {value}" for label, value
                                   in zip(item.labels, item.texts, strict=True))
                preview = "Formu doldur:\n" + fields
            elif operation == MENU_EXPAND:
                preview = "Menüyü aç: " + item.labels[0]
            else:
                preview = " / ".join(item.labels)
            desktop.target_observed(item.stop, choice, f"{title} · {preview}")
        return True
    if desktop_control and type(item) is DesktopTargetControl and item.request.ui.action_id == FIND_VISIBLE_TEXT:
        if item.stop.is_set():
            return True
        try:
            device.wait_for_desktop_handoff(item.source_window, item.stop, expected=item.target)
            source = device.find_visible_text(item.target, item.binding, cancelled=item.stop)
            status = {"uia": "Metin erişilebilirlik bilgisinde bulundu.",
                      "ocr": "Metin yerel OCR ile bulundu.",
                      None: "Aranan satır doğrulanamadı."}[source]
            if not item.stop.is_set():
                desktop.request_status(status)
        except (OSError, ValueError):
            if not item.stop.is_set():
                desktop.request_status("Ekran güvenli biçimde okunamadı.")
        finally:
            item.stop.set()
            desktop.target_finished(item.stop)
        return True
    if type(item) is DesktopSavedNotepad and item.verify_stop is not None:
        desktop.notice("Not Defteri’ndeki açık sekmenin üstünde imleci tut.")
        try:
            device.verify_open_saved_notepad(
                item.path, item.text, cancelled=item.verify_stop, saved_identity=item.saved_identity)
        except (OSError, ValueError):
            status = "Açık sekmenin tam yolu doğrulanamadı. Dosya tekrar açılmadı."
        else:
            status = "Açık sekmenin tam yolu doğrulandı. Dosya tekrar açılmadı."
        if not item.verify_stop.is_set():
            desktop.request_status(status)
        return True
    return False


def handle_desktop_control(item, request, *, desktop, worker, scope, ui_origin, received, log,
                           on_working, plans, report, control_proposal, publish_direct, publish):
    """Run a recorded desktop control through the existing verdict and delivery callbacks."""
    if type(item) is DesktopCalculatorRead:
        proposal = control_proposal(READ_CALCULATOR_RESULT, "calculator")
        _, receipt, _ = report(
            log, Instruction(request, proposal), worker.typed_catalog, scope, received,
            workers=worker.registry, verifiers=worker.verifiers, on_working=on_working,
            can_apply=desktop.local_effect_allowed, plans=plans)
        desktop.calculator_result(None if receipt is None else receipt.observed)
        return
    if type(item) is DesktopTargetControl:
        try:
            worker.device.wait_for_desktop_handoff(item.source_window, item.stop, expected=item.target)
            operation = request.ui.action_id
            if operation == FOREGROUND_FORM:
                first_text, second_text = item.texts
                proposal = ActionProposal(operation, (Argument(
                    worker.typed_catalog.hub.get(operation).arguments[0].name, item.binding),
                    Argument("text", first_text), Argument("second_text", second_text)))
            else:
                proposal = control_proposal(operation, item.binding)
        except (OSError, ValueError):
            desktop.request_status("Aynı pencere doğrulanamadı. İşlem yapılmadı.")
        else:
            publish_direct(
                log, request, proposal, worker.typed_catalog, ui_origin, received, speak=False,
                can_apply=lambda: not item.stop.is_set() and desktop.local_effect_allowed(),
                success={MENU_EXPAND: "Menü açıldı ve doğrulandı.",
                         FOREGROUND_SELECT: "Arama sonucu seçildi ve doğrulandı.",
                         FOREGROUND_FORM: "İki alan dolduruldu ve doğrulandı."}[operation])
        finally:
            desktop.target_finished(item.stop)
        return
    if type(item) is DesktopNewText:
        proposal = ActionProposal(
            SAVE_NEW_TEXT, (Argument("path", item.path), Argument("text", item.text)))
        success = "Yeni metin dosyası kaydedildi ve doğrulandı."
    elif type(item) is DesktopSavedNotepad:
        proposal = ActionProposal(
            OPEN_SAVED_NOTEPAD, (Argument("path", item.path), Argument("text", item.text),
                                 Argument("saved_identity", item.saved_identity)))
        desktop.notice("Açılan sekmenin üstünde imleci tut: Jarvis tam yolu doğrulayacak.")
        success = "Not Defteri’nde doğru dosyanın açıldığı doğrulandı."
    else:
        try:
            binding = worker.device.notepad_return_binding(item.source_window)
        except OSError:
            publish(request, "Not Defteri\u2019ne d\u00f6n\u00fclemedi. Jarvis \u00f6ndeyken yaln\u0131zca bir Not Defteri penceresi a\u00e7\u0131k olmal\u0131.", speak=False)
            return
        proposal = control_proposal(WINDOW_ACTIVATE, binding)
        success = "Not Defteri \u00f6ne getirildi."
    verified = publish_direct(log, request, proposal, worker.typed_catalog, ui_origin, received,
                              speak=False, can_apply=desktop.local_effect_allowed, success=success)
    if verified is not None and type(item) is DesktopNewText:
        desktop.saved_text(item.path, item.text, verified.observed)
