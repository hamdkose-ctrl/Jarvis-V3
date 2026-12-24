"""Conversation context, pending results and reference questions for text sessions."""
from dataclasses import replace
from datetime import datetime, timezone

from jarvis.brain import recall_allowed
from jarvis.recall.context import MAX_HISTORY, build_context
from jarvis.core_goals import GoalLifecycle, GoalResolution, GoalStorageError, describe_resolution
from jarvis.datapolicy import contains_secret
from jarvis.decision import TaskShape
from jarvis.desktop_session import DesktopResult
from jarvis.recall.memory import HistoryTurn
from jarvis.request import ContextReference


def background_history(core, conversation_id, history):
    """Read-only projection: Core still owns execution, results and delivery."""
    turns = {turn.request.request_id: turn for turn in history}
    results = {}
    for state in core.presented_plan_results(conversation_id, turns):
        request_id = state.last_request_id or state.original_request_id
        message = describe_resolution(GoalResolution(state=state))
        if not (turns[request_id].reply or "").startswith(message):
            results.setdefault(request_id, []).append(message)
    return {request_id: tuple(messages) for request_id, messages in results.items()}


def result_request_id(state):
    return state.last_request_id or state.original_request_id


def desktop_result(core, memory, state, text, *, pending=True):
    request_id = result_request_id(state)

    def visible():
        return request_id in memory.existing_turn_ids(state.conversation_id, (request_id,))

    def acknowledge():
        if visible():
            core.presented(state)

    return DesktopResult((state.identity.profile_id, state.conversation_id,
                          state.identity.goal_id, state.version), text,
                         acknowledge if pending else None, visible)


def desktop_transcript(core, memory, conversation_id, history, pending, workers):
    """Rebuild the transcript from surviving turns and their canonical Core results."""
    if conversation_id is None:
        return ()
    by_request = {turn.request.request_id: [] for turn in history}
    for state in core.presented_plan_results(conversation_id, by_request, include_direct=True):
        by_request[result_request_id(state)].append((state, None, False))
    for state, text in pending:
        by_request.setdefault(result_request_id(state), []).append((state, text, True))

    def project(turn, results):
        direct = any(state.task_shape is TaskShape.DIRECT for state, _, _ in results)
        if turn is not None:
            yield HistoryTurn(turn.request) if direct else turn
        for state, text, needs_ack in results:
            # Keep the original foreground wording only when it cannot hide a
            # Core artifact-version or unknown-effect recheck on reopening.
            if (state.task_shape is TaskShape.DIRECT and turn is not None and turn.reply
                    and state.lifecycle is not GoalLifecycle.UNKNOWN
                    and not any(isinstance(step.observed, ContextReference) for step in state.steps)):
                text = turn.reply
            if text is None:
                text = core.delivery(state, workers=workers)
            yield desktop_result(core, memory, state, text, pending=needs_ack)

    rows = []
    for turn in history:
        rows.extend(project(turn, by_request.pop(turn.request.request_id)))
    for results in by_request.values():
        rows.extend(project(None, results))
    return tuple(rows)


def pending_deliveries(goal_core, memory, conversation_id, registered_workers, *, connected_desktop):
    pending = goal_core.pending_results(conversation_id)
    # Core keeps its goal and receipt, but forgotten turns cannot receive a plan result.
    if conversation_id is None:
        visible_pending = tuple(state for state in pending if
                                not connected_desktop and state.task_shape is TaskShape.DIRECT)
    else:
        surviving_requests = memory.existing_turn_ids(conversation_id, tuple(
            state.last_request_id or state.original_request_id for state in pending
            if connected_desktop or state.task_shape is not TaskShape.DIRECT))
        visible_pending = tuple(state for state in pending if (not connected_desktop and state.task_shape is TaskShape.DIRECT)
                                or result_request_id(state) in surviving_requests)
    pending_results = tuple((state, goal_core.delivery(state, workers=registered_workers))
                            for state in visible_pending)
    return pending_results


def prepare_turn_context(memory, goal_core, conversation_id, request, request_origin, *,
                         route, allow_remote_recall, allow_alternative):
    cards, more, questions, goal_store_failed = (), False, (), False
    goal_observation = None
    if route is not None:
        try:
            # Reconcile a committed Core answer before the model sees the old question.
            pending = memory.open_question(conversation_id)
            while pending is not None:
                committed = goal_core.committed_source_answer(
                    conversation_id, pending.request_id, request, origin=request_origin)
                if committed is None:
                    break
                memory.answer_question(conversation_id, pending.request_id,
                                       answered_by=committed.source_answered_by)
                pending = memory.open_question(conversation_id)
            goal_observation = goal_core.observe(conversation_id, request, origin=request_origin)
            cards, more, questions = (goal_observation.cards, goal_observation.more,
                                      goal_observation.questions)
        except GoalStorageError:
            cards, more, questions = (), False, ()
            goal_store_failed = True
    # GoalCore already checked this request's owner, profile and conversation.
    # Observe only its returned versioned cards/questions before Context checks them.
    goal_origin = replace(request_origin, available_references=tuple(dict.fromkeys(
        request_origin.available_references + tuple(item.reference for item in cards + questions))))
    # Memory supplies one atomic snapshot of the observed conversation sources.
    context = build_context(memory, conversation_id, request, origin=goal_origin,
                            history_limit=MAX_HISTORY, observe_outputs=True,
                            goal_cards=cards, goal_questions=questions, more_goal_cards=more)
    if recall_allowed(route, allow_remote_recall, allow_alternative) and not goal_store_failed:
        try:
            delivered = background_history(goal_core, conversation_id, context.history[-MAX_HISTORY:])
        except GoalStorageError:
            delivered = {}
        results = tuple((source_id, message) for source_id, items in delivered.items()
                        for message in items if not contains_secret(message))[-MAX_HISTORY:]
        context = replace(context, background_results=results)
    request = context.request
    goal_origin = replace(goal_origin, available_references=tuple(dict.fromkeys(
        goal_origin.available_references + context.available_references)))
    return context, goal_origin, goal_store_failed, goal_observation


def resolve_turn_reference(context, decision, memory, conversation_id, request, pending, sources, *,
                           source_answer, source_valid, record_question):
    """Resolve or ask for a previous reply in the existing conversation context."""
    unresolved = source_answer and not source_valid
    if source_answer and source_valid and not decision.missing_fields:
        memory.answer_question(conversation_id, pending.request_id, answered_by=request.request_id)
    if sources and not unresolved:
        resolved = [context.resolve(ref).status.value for ref in sources]
        print("JARVIS: Kaynak: " + ",".join(resolved), flush=True)
    if unresolved or ("reference" in decision.missing_fields
                      and context.requires_user_question()):
        if pending is None:
            memory.ask(conversation_id, request.request_id,
                       reference_kind=context.available_references[0].kind,
                       asked_at=datetime.now(timezone.utc))
            record_question()
        return "Hangi önceki yanıtı kastediyorsun?"
    return None
