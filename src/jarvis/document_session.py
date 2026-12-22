"""Document-specific input binding and local delivery for the existing text session."""

from asyncio import run
from dataclasses import replace
import re

from .candidates import Candidate, CandidateKind, CandidateSnapshot
from .context import ConversationContext
from .core import Instruction
from .core_goals import GoalLifecycle
from .decision import ActionProposal, Argument, DecisionKind, GoalRelation, TaskShape
from .file_changes import ChangeKind, FolderPreviewRead, select_folder_preview
from .file_documents import (DOCUMENT_ISOLATION_UNAVAILABLE, FileObservationError, SelectedPdfSearch,
                             SelectedStructuredPreview, SelectedSummaryPreview, display_name)
from .document_discovery import draft_document_search_phrases, draft_workbook_filter, literal_focus_excerpts, search_candidates, summarize_local_document
from .provider import ModelAccess, ModelClass, ModelRoute, ProviderError
from .file_events import FolderWatchRead
from .document_report import CsvReportRead, SelectedWorkbookSearch, WorkbookReportInput
from .request import ContextReference
from .windows_worker import (READ_CSV_REPORT, READ_FOLDER_INVENTORY, READ_SELECTED_TEXT,
                             MOVE_SELECTED_FILE, QUARANTINE_SELECTED_FILE, RESTORE_SELECTED_MOVE, RENAME_SELECTED_FILE, SAVE_CSV_REPORT, SAVE_DOCUMENT_EXPORT,
                             SEARCH_FOLDER_CONTENT, WATCH_SELECTED_FOLDER)


def attached_text_context(conversation_id, request):
    """Expose one opaque selection, without file details, history, or goal cards."""
    attachment = Candidate(CandidateKind.SELECTED_FILE, request.request_id, "selected document",
                           "explicit_local_attachment")
    observed = CandidateSnapshot(request.owner_id, request.profile_id, request.created_at, (attachment,))
    return ConversationContext(conversation_id, request, (), (), candidates=observed)


def _read_preview(request, selection, ref, scope, worker, report, decision, catalog, *, instruction=None):
    selection_scope = replace(scope, request_id=request.request_id, available_references=(ref,))
    with worker.bind_document_input(request, None, None, ref.reference_id, selection):
        return report(decision, catalog, selection_scope, instruction=instruction)


_WORD_PARAGRAPH = re.compile(r"body:block:([1-9][0-9]{0,5}):(?:paragraph|text)")


def _summary_display_values(observed, matches):
    selected = tuple(match.citation.value for match in matches)
    if observed.source.path.suffix.casefold() != ".docx":
        return tuple((value, False) for value in selected)

    # Add only the immediately adjacent original Word paragraphs, explicitly
    # labeled as context. A table, blank paragraph or skipped block is a boundary.
    primary = {value.location for value in selected}
    blocks = set()
    for value in selected:
        coordinate = _WORD_PARAGRAPH.fullmatch(value.location)
        if coordinate is not None:
            number = int(coordinate[1])
            blocks.update((number - 1, number + 1))
    result = []
    for value in observed.values:
        if value.location in primary:
            result.append((value, False))
            continue
        coordinate = _WORD_PARAGRAPH.fullmatch(value.location)
        if (coordinate is not None and int(coordinate[1]) in blocks
                and value.kind == "text" and value.text.strip() and len(value.text) <= 500):
            result.append((value, True))
    return tuple(result)


def _document_summary(desktop, selection, request, hub, route, profile, *, local_model):
    cancelled = selection.selection.cancelled or (lambda: False)
    if cancelled():
        return None
    try:
        observed = selection.observed
        candidates = search_candidates(select_folder_preview(observed.source.path.parent), (observed,),
                                       focus=selection.focus)
        result = literal_focus_excerpts(candidates, selection.focus)
        if result is None and local_model:
            result = run(summarize_local_document(hub, profile, request, route=route, candidates=candidates,
                                                  focus=selection.focus))
    except FileObservationError:
        result = None
    if result is None or not result.matches or cancelled() or not desktop.local_effect_allowed():
        return None
    literal = result.status == "literal_excerpts"
    title = "Kaynakl\u0131 al\u0131nt\u0131lar" if literal else "Kaynakl\u0131 \u00f6zet"
    lines = [f"{title}: {display_name(observed.source.path.name)}"]
    if "selected_pdf_text_layer" in observed.limitations:
        lines.append(f"PDF metin katman\u0131 okundu: {len(observed.values)} sayfa. OCR yap\u0131lmad\u0131.")
    elif "selected_pdf_full_ocr" in observed.limitations:
        lines.append(f"{len(observed.values)} sayfa OCR ile okundu. Metin tahminidir; kritik de\u011feri sayfadan kontrol et.")
    else:
        lines.append("Yaln\u0131zca okunan b\u00f6l\u00fcmden \u00f6zg\u00fcn al\u0131nt\u0131lar; belgenin tamam\u0131 \u00f6zetlenmedi.")
    if len(candidates.excerpts) < candidates.available_excerpts:
        purpose = "al\u0131nt\u0131" if literal else "\u00f6zet"
        lines.append(f"Okunan {candidates.available_excerpts} par\u00e7an\u0131n {len(candidates.excerpts)} tanesi "
                     f"{purpose} i\u00e7in de\u011ferlendirildi.")
    if literal:
        lines.append("Tam ifadeyi i\u00e7eren en fazla 3 par\u00e7a. Model kullan\u0131lmad\u0131.")
    for value, context in _summary_display_values(observed, result.matches):
        parts = value.location.split(":")
        if len(parts) == 2 and parts[0] == "page" and parts[1].isdigit():
            label = "Sayfa " + parts[1]
        elif len(parts) == 4 and parts[:2] == ["body", "block"] and parts[2].isdigit():
            label = "Belge bölümü " + parts[2]
        else:
            label = display_name(value.location)
        if context:
            label += " (ba\u011flam)"
        if value.kind == "ocr":
            label += " (OCR)"
        # The verified match selects a source excerpt. Showing only the
        # model's substring can drop a negation, condition, or unit.
        lines.append(f"{label}: {value.text}")
    return "\n".join(lines)


def present_document_draft(item, *, desktop, hub, route, profile):
    action = item.request.ui.action_id
    handlers = {
        "document.text_query_draft": (draft_document_search_phrases, desktop.text_query_draft_result),
        "document.workbook_filter_draft": (draft_workbook_filter, desktop.workbook_draft_result),
    }
    if action not in handlers or not desktop.local_effect_allowed():
        return
    draft, deliver = handlers[action]
    options = {"english_passages": True} if (action == "document.text_query_draft" and getattr(item, "english_passages", False)) else {}
    result = run(draft(hub, profile, route, item.request, item.text, **options))
    if desktop.local_effect_allowed():
        deliver(result)


def present_selected_document(item, *, desktop, worker, scope, report,
                              hub=None, route=None, profile=None):
    """Bind a picker action and present only the verified local observation."""
    if not desktop.local_effect_allowed():
        return
    request = item.request
    mode = request.ui.action_id
    summarizing = type(item.selection) is SelectedSummaryPreview
    if summarizing:
        try:
            eligible = (hub is not None and profile is not None and isinstance(route, ModelRoute)
                        and route.access is ModelAccess.LOCAL and
                        hub.route_for(ModelClass.RESEARCH, provider_id=route.provider_id,
                                      model_id=route.model_id, local_only=True) == route)
        except ProviderError:
            eligible = False
        if mode != READ_SELECTED_TEXT or (not eligible and not item.selection.focus):
            desktop.document_summary_result(None)
            return
    if mode == READ_FOLDER_INVENTORY:
        kind = CandidateKind.SELECTED_FOLDER
        selection = FolderPreviewRead(item.selection)
    elif mode == SEARCH_FOLDER_CONTENT:
        kind = CandidateKind.SELECTED_FOLDER
        selection = item.selection
        if selection.index_mode is not None:
            if profile is None or request.profile_id != profile.root.name:
                desktop.folder_search_result(None)
                return
            # Only the active, trusted local session supplies the index destination.
            selection.index_path = profile.data_dir / "document-index.sqlite3"
    elif mode == WATCH_SELECTED_FOLDER:
        kind = CandidateKind.SELECTED_FOLDER
        selection = FolderWatchRead(item.selection, lambda: not desktop.local_effect_allowed())
    elif mode == READ_CSV_REPORT:
        kind = CandidateKind.SELECTED_CSV_SET
        selection = CsvReportRead(item.selection)
    elif mode == READ_SELECTED_TEXT:
        kind = CandidateKind.SELECTED_FILE
        selection = item.selection
        if ((isinstance(selection, SelectedWorkbookSearch) and selection.index_mode is not None)
                or (isinstance(selection, SelectedPdfSearch) and selection.use_index)):
            if profile is None or request.profile_id != profile.root.name:
                desktop.selected_file_result(None)
                return
            selection = replace(selection, index_path=profile.data_dir / "document-index.sqlite3")
    else:
        return
    ref = ContextReference(kind.value, request.request_id)
    proposal = ActionProposal(mode, (Argument("selection", ref),))
    receipt, problem = _read_preview(request, selection, ref, scope, worker, report,
                                     Instruction(request, proposal), worker.typed_catalog)
    if mode == READ_SELECTED_TEXT:
        if summarizing:
            text = None
            if receipt is not None and selection.observed is not None and desktop.local_effect_allowed():
                text = _document_summary(desktop, selection, request, hub, route, profile, local_model=eligible)
            desktop.document_summary_result(text)
            if receipt is None and selection.selection.ocr_focus and problem != DOCUMENT_ISOLATION_UNAVAILABLE:
                desktop.notice("OCR tamamlanmad\u0131 veya t\u00fcm sayfalar taranm\u0131\u015f de\u011fil; \u00f6zet g\u00f6sterilmedi.")
            if receipt is None and selection.selection.whole_pdf and problem != DOCUMENT_ISOLATION_UNAVAILABLE:
                desktop.notice("T\u00fcm PDF metni okunamad\u0131. Taranm\u0131\u015f veya s\u0131n\u0131r\u0131 a\u015fan PDF'lerde tek sayfa se\u00e7.")
        else:
            desktop.selected_file_result(None if receipt is None else receipt.observed)
            if (receipt is None and type(selection) is SelectedStructuredPreview and selection.page_range is not None
                    and problem != DOCUMENT_ISOLATION_UNAVAILABLE):
                desktop.notice("PDF aral\u0131\u011f\u0131 do\u011frulanamad\u0131. Metinli PDF ve daha k\u0131sa bir aral\u0131k dene.")
        if receipt is None and problem == DOCUMENT_ISOLATION_UNAVAILABLE:
            desktop.notice("Ağ yalıtımı doğrulanamadı. Belge açılmadı; belge oturumu kapatıldı.")
    elif mode == READ_CSV_REPORT:
        desktop.csv_report_result(None if receipt is None else receipt.observed,
                                  preview=None if receipt is None else selection.preview)
    elif mode == SEARCH_FOLDER_CONTENT:
        desktop.folder_search_result(None if receipt is None else receipt.observed,
                                     entries=() if receipt is None else selection.entries)
        if receipt is None and problem == DOCUMENT_ISOLATION_UNAVAILABLE:
            desktop.notice("A\u011f yal\u0131t\u0131m\u0131 do\u011frulanamad\u0131; klas\u00f6rdeki PDF aramas\u0131 durduruldu.")
    elif mode == WATCH_SELECTED_FOLDER:
        desktop.folder_watch_result(None if receipt is None else receipt.observed)
    elif receipt is None:
        desktop.selected_folder_result(None)
    else:
        desktop.selected_folder_result(receipt.observed, entries=selection.entries)


def present_file_move(item, *, desktop, worker, publish):
    request, selection = item.request, item.selection
    operation = request.ui.action_id
    proposal = ActionProposal(operation, (Argument("selection", request.request_id),))
    restore = operation == RESTORE_SELECTED_MOVE
    if restore:
        if selection.previous is None:
            return
        message = {
            ChangeKind.QUARANTINE: "Ayırma geri alındı ve doğrulandı.",
            ChangeKind.MOVE: "Taşıma geri alındı ve doğrulandı.",
            ChangeKind.RENAME: "Yeniden adlandırma geri alındı ve doğrulandı.",
        }.get(selection.previous.change.kind)
        if message is None:
            return
    elif operation == RENAME_SELECTED_FILE:
        message = "Dosya yeniden adlandırıldı ve doğrulandı."
    elif operation == QUARANTINE_SELECTED_FILE:
        message = "Dosya silinmeden ayırma klasörüne alındı ve doğrulandı."
    elif operation == MOVE_SELECTED_FILE:
        message = "Dosya taşındı ve doğrulandı."
    else:
        return
    with worker.bind_document_input(request, None, None, request.request_id, selection):
        receipt = publish(request, proposal, worker.typed_catalog, speak=False,
                          can_apply=desktop.local_effect_allowed, success=message)
    if not restore:
        desktop.file_move_result(selection.observed if receipt is not None else None)


def present_document_export(item, *, desktop, worker, publish):
    request, binding = item.request, item.binding
    proposal = ActionProposal(SAVE_DOCUMENT_EXPORT, (Argument("path", str(binding.path)),))
    with worker.bind_document_input(request, None, None, request.request_id, binding):
        receipt = publish(request, proposal, worker.typed_catalog, speak=False,
                          can_apply=desktop.local_effect_allowed,
                          success="Yeni dosya kaydedildi ve yeniden okunarak doğrulandı.")
    if receipt is not None and binding.observed is not None:
        desktop.verified_document_export(binding.observed, ticket=item.ticket)


def present_csv_save(item, *, desktop, worker, publish):
    request, binding = item.request, item.binding
    proposal = ActionProposal(SAVE_CSV_REPORT, (Argument("path", str(binding.path)),
                                                Argument("report_digest", binding.preview.digest)))
    title = "Excel raporu" if isinstance(binding.preview.selection, WorkbookReportInput) else "CSV raporu"
    with worker.bind_document_input(request, None, None, request.request_id, binding):
        receipt = publish(request, proposal, worker.typed_catalog, speak=False, can_apply=desktop.local_effect_allowed,
                          success=f"{title} yeni dosyaya kaydedildi ve yeniden açılarak doğrulandı.")
    if receipt is not None and binding.observed is not None:
        desktop.verified_report_output(binding.observed, ticket=item.ticket)


def present_attached_text(item, decision, context, *, desktop, worker, scope, report, status):
    """Accept only the exact read of the user-selected text; Core still authorizes it."""
    ref, = context.candidates.references()
    request = item.request
    proposal = ActionProposal(READ_SELECTED_TEXT, (Argument("selection", ref),))
    if (decision.kind is not DecisionKind.TASK or decision.relation is not GoalRelation.NEW
            or decision.task_shape is not TaskShape.DIRECT or decision.action != proposal
            or decision.references != (ref,) or decision.missing_fields
            or decision.plan_seed is not None or decision.local_effect is not None):
        status("Ekli dosya a\u00e7\u0131lmad\u0131. Yerel \u00f6nizleme istiyorsan dosyay\u0131 tekrar ekleyip belirt.")
        return
    if not desktop.local_effect_allowed():
        return
    receipt, _ = _read_preview(request, item.selection, ref, scope, worker, report,
                            decision, worker.attached_text_catalog, instruction=Instruction(request, proposal))
    desktop.selected_file_result(None if receipt is None else receipt.observed)


def present_document_transfer(final, *, desktop, path, text, save_id, open_id, ticket):
    """Keep the verified save and existing read-only recheck tied to the same transfer."""
    saved, opened = final.steps
    if saved.step_id == save_id and saved.lifecycle is GoalLifecycle.SUCCEEDED:
        desktop.verified_output(path, text, saved.observed, ticket=ticket)
        if opened.step_id == open_id and opened.lifecycle is GoalLifecycle.UNKNOWN:
            desktop.saved_text(path, text, saved.observed, verify_only=True, ticket=ticket)
