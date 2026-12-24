"""Written session announcements, reply publishing and owned cleanup."""
from dataclasses import replace
from datetime import datetime, timezone

from jarvis.core_goals import GoalLifecycle
from jarvis.providers.provider import ModelAccess
from jarvis.request import RequestSource


def announce_session(source, route, conversation_id, *, hub, task_class,
                     allow_alternative, allow_remote_recall, desktop):
    print(("JARVIS: Sesli giriş açık. " if source is RequestSource.VOICE else "JARVIS: Yazılı giriş açık. ") + (
        "Model seçilmedi. Kesin saat, tarih ve ses komutları etkin." if route is None
        else f"Model denemesi: {route.provider_id}/{route.model_id}. "
             "Yalnız doğrulanabilen yerel işlemler yürütülür."), flush=True)
    if conversation_id is not None:
        print(f"JARVIS: Konuşma: {conversation_id}", flush=True)
    if route is not None:
        if route.access is ModelAccess.LOCAL:
            privacy_notice = ("Yerel model oturumu; model isteği uzak sağlayıcıya aktarılmaz. "
                              "Bu konuşma yalnız yerel modelle tekrar açılabilir.")
        else:
            privacy_notice = (f"İstek ve etkin konuşma bağlamı {route.provider_id} sağlayıcısına "
                              "gönderilebilir. Özel veri için --local-only ile ayrı oturum aç.")
            if conversation_id is not None:
                privacy_notice += " Açılan konuşmanın hedef bağlamı da modele gidebilir."
            if allow_remote_recall:
                privacy_notice += " Geniş kayıtlı hafıza paylaşımına izin verdin."
        print("JARVIS: " + privacy_notice, flush=True)
        if desktop is not None:
            desktop.notice(privacy_notice)
    if allow_alternative:
        alternatives = hub.alternatives_for(route, task_class)
        names = ", ".join(f"{item.provider_id}/{item.model_id}" for item in alternatives)
        notice = (f"Ücretsiz alternatifler sırayla izinli: {names}. "
                  "İstek içeriği bu sağlayıcıya gönderilebilir; özel veri kullanma.")
        print("JARVIS: " + notice, flush=True)
        if desktop is not None:
            desktop.notice(notice)


def publish_reply(memory, conversation_id, request, response, receipt, *,
                  turn, speak, model_text, model_response_prefix, desktop, output, spoken_response,
                  result=None, store_reply=True):
    original = None if turn is None or not model_text else turn.original_reply
    if original is not None:
        original = replace(original, text=model_response_prefix + original.text)
    if store_reply:
        memory.record_reply(conversation_id, request.request_id, response,
                            provider_id=None if turn is None else turn.provider_id,
                            model_id=None if turn is None else turn.model_id,
                            memory_sources=turn.memory_sources if turn is not None and model_text else (),
                            original=original,
                            created_at=datetime.now(timezone.utc))
    print("JARVIS: " + response, flush=True)
    if desktop is not None:
        spoken = spoken_response(response, receipt) if speak else None
        if result is None:
            desktop.reply(response, spoken)
        else:
            desktop.reply(response, spoken, result=result)
    elif output is not None and speak:
        output.speak(spoken_response(response, receipt))



def close_session(plans, browser_worker, output):
    try:
        plans.close()
    finally:
        try:
            if browser_worker is not None:
                browser_worker.close()
        finally:
            if output is not None:
                output.stop()

def offer_calculator_recheck(final, *, desktop, path, text, save_id, open_id, ticket):
    """Offer a read-only recheck when the existing Notepad transfer is uncertain."""
    saved, opened = final.steps
    if (saved.step_id == save_id and saved.lifecycle is GoalLifecycle.SUCCEEDED
            and opened.step_id == open_id and opened.lifecycle is GoalLifecycle.UNKNOWN):
        desktop.saved_text(path, text, saved.observed, verify_only=True, ticket=ticket)
