"""Apply the written session's existing reflex and model dispatch paths."""
import asyncio

from jarvis.brain import BrainContractError
from jarvis.recall.context import with_recall
from jarvis.providers.provider import ProviderError, ProviderProblem


def handle_reflex(request, *, attached, log, session_id, received, catalog, request_origin,
                  output, desktop, match, now, record, publish, publish_direct):
    # A context-free protocol command cannot consume a pending question.
    reflex_started = now()
    proposal = None if attached else match(request)
    if proposal is not None:
        reflex_finished = now()
        record(log, session_id, "request.received", "ok", received, request=request)
        record(log, session_id, "reflex.matched", "ok", reflex_started,
               finished=reflex_finished, request=request)
        if proposal.capability_id == "voice.mute":
            if output is None or not output.available:
                response = "JARVIS ses çıkışı kullanılamıyor."
            else:
                if desktop is None:
                    output.set_muted(True)
                else:
                    desktop.set_muted(True)
                response = "JARVIS sesi kapatıldı."
            publish(request, response, speak=False)
        else:
            publish_direct(log, request, proposal, catalog, request_origin, received)
        return True
    return False


def decide_session_turn(brain_decide, hub, profile, context, brain_catalog, *, route, attached,
                        allow_alternative, allow_remote_recall, level_experiment, memory,
                        conversation_id, request, local_only, on_event, record, log, session_id,
                        received, request_status):
    try:
        turn = asyncio.run(brain_decide(
            hub, profile, context, brain_catalog, route=route,
            allow_alternative=allow_alternative, allow_remote_recall=allow_remote_recall and not attached,
            **({"allow_level_slots": True} if level_experiment and not attached else {}),
            lookup_record=None if attached else lambda target: memory.match_record(
                conversation_id, request, label=target.label, mention=target.mention),
            load_recall=None if attached else lambda: with_recall(memory, context, include_local_only=local_only),
            on_event=on_event))
    except ProviderError as error:
        record(log, session_id, "model.failed", "error", received,
               request=request, error_code=error.problem.value)
        wait = (f" Yaklaşık {error.retry_after} saniye sonra tekrar denenebilir."
                if error.retry_after is not None else "")
        if error.problem is ProviderProblem.LOCAL_CAPACITY:
            request_status("Yerel model başlatılmadı: çalışma belleği doğrulanamadı, kaynak yetersiz veya kayıt sürüyor.")
        else:
            request_status("Model yanıtı alınamadı (" + error.problem.value + ")." + wait)
    except KeyboardInterrupt:
        record(log, session_id, "model.cancelled", "cancelled", received, request=request)
        raise
    except BrainContractError:
        # One bounded repair already ran; guessing further is not a decision.
        record(log, session_id, "brain.invalid", "not_processed", received,
               request=request, error_code="contract_mismatch")
        request_status("Model geçerli bir karar üretemedi. Bu istek için işlem yapılmadı.")
    else:
        return True, turn
    return False, None
