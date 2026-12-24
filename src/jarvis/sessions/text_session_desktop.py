"""Existing desktop command handling, separate from session entry and recording."""

from jarvis.conversation_view import FIND_VISIBLE_TEXT
from jarvis.desktop_session import DesktopSavedNotepad, DesktopTargetControl
from jarvis.windows_worker import FOREGROUND_FORM, FOREGROUND_SELECT, MENU_EXPAND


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
