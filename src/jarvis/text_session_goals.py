"""Coordinate existing Goal Core calls for a written session turn."""
import asyncio

from .core_goals import CONTROL_REFERENCES, BrainFeedback, GoalConflict, GoalResolution, GoalStorageError, describe_resolution
from .decision import DecisionKind, GoalRelation
from .plan_model import PlanUnavailable
from .provider import ProviderError


def resolve_turn_goal(context, decision, request, goal_core, conversation_id, goal_origin,
                      goal_observation, *, goal_store_failed, local_level_catalog):
    pending = context.open_question
    sources = tuple(ref for ref in decision.references if ref.kind not in CONTROL_REFERENCES)
    source_answer = (pending is not None and decision.relation is GoalRelation.CONTINUE
                     and bool(sources) and sources == decision.references)
    source_valid = (not source_answer or
                    (len(sources) == 1 and sources[0] in context.question_outputs))
    try:
        if goal_store_failed and decision.kind is DecisionKind.TASK:
            raise GoalStorageError("goal store unavailable")
        goal_resolution = goal_core.resolve(
            decision, conversation_id, origin=goal_origin, cards=context.goal_cards,
            source_selection_valid=source_valid,
            source_question_id=pending.request_id if source_answer else None,
            observation=goal_observation,
            local_level_catalog=local_level_catalog,
        )
    except GoalStorageError:
        goal_resolution = GoalResolution(feedback=BrainFeedback(
            request.request_id, "goal_store_unavailable", ("goal",)))
    return goal_resolution, pending, sources, source_answer, source_valid


def install_turn_plan(propose_plan, hub, profile, state, decision, catalog, *,
                      route, goal_core, goal_origin, request, conversation_id, registered_workers,
                      allow_alternative, log, session_id, received, record, on_event, response):
    installed = False
    try:
        proposal = asyncio.run(propose_plan(
            hub, profile, state, decision, catalog, route=route,
            available_references=goal_origin.available_references,
            allow_alternative=allow_alternative,
            on_event=on_event))
        state = goal_core.install_plan(
            proposal, request, conversation_id, origin=goal_origin,
            catalog=catalog, workers=registered_workers,
            expected_expert_id=decision.expert_id,
            expected_domain_id=decision.domain_id)
        installed = True
        response = describe_resolution(GoalResolution(state=state))
        record(log, session_id, "plan.installed", "ok", received, request=request, goal=state)
    except PlanUnavailable as error:
        record(log, session_id, "plan.unavailable", "waiting", received,
               request=request, error_code=str(error))
        response += " Plan henüz oluşturulmadı; uygun yetenek veya geçerli plan yok."
    except ProviderError as error:
        record(log, session_id, "plan.unavailable", "waiting", received,
               request=request, error_code=error.problem.value)
        response += " Plan için model erişimi sağlanamadı."
    except (GoalConflict, GoalStorageError):
        record(log, session_id, "plan.conflict", "waiting", received,
               request=request, error_code="plan_conflict")
        response = "Hedef değişti veya plan güvenle kabul edilemedi; yeni plan kurulmadı."
    return state, response, installed
