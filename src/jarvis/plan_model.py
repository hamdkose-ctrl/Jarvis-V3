"""Model-assisted domain plan proposal, using the existing provider and catalog.

No general intent classification, new router, permission, state mutation or dispatch.
"""

from dataclasses import asdict
import json

from .capability import Support
from .decision import BrainDecision, DecisionKind, GoalRelation, TaskShape
from jarvis.providers.provider import ModelCall, ModelClass, ModelMessage, MessageRole, OutputMode
from .runtime import GoalLifecycle
from .wire import decode_plan_proposal


class PlanUnavailable(ValueError):
    """No suitable proposal was produced; the goal remains recorded."""


async def propose_plan(provider, profile, state, decision: BrainDecision, catalog, *,
                       route, available_references=(), allow_alternative=False, on_event=None):
    """Use the chosen existing route for domain planning only, not another Brain decision."""
    if (not isinstance(decision, BrainDecision) or decision.kind is not DecisionKind.TASK
            or decision.missing_fields
            or decision.relation not in (GoalRelation.NEW, GoalRelation.ADD, GoalRelation.CHANGE,
                                         GoalRelation.CONTINUE, GoalRelation.RESUME)
            or state.task_shape not in (TaskShape.BATCH, TaskShape.LONG)
            or state.current_plan is not None
            or state.lifecycle not in (GoalLifecycle.CREATED, GoalLifecycle.RUNNING)
            or (state.identity.owner_id, state.identity.profile_id) !=
               (decision.request.owner_id, decision.request.profile_id)
            or decision.request.request_id != (state.last_request_id or state.original_request_id)):
        raise PlanUnavailable("plan_not_needed")
    # The Brain's explicit expert choice scopes this proposal. Cross-domain planning
    # is possible only when the Brain did not assign the work to one expert.
    capabilities = tuple(cap for cap in catalog.hub.capabilities
                         if cap.support is Support.SUPPORTED
                         and (decision.expert_id is None or cap.expert_id == decision.expert_id)
                         and (decision.domain_id is None or cap.domain_id == decision.domain_id))
    if not capabilities:
        raise PlanUnavailable("no_available_capability")
    from .capability import CapabilityHub
    scoped_hub = CapabilityHub(capabilities)
    system = (
        "JARVIS alan planlaması: Brain hedefi ve görev biçimini zaten belirledi. "
        "Niyeti yeniden sınıflandırma, izin verme, araç çalıştırma veya başarı iddia etme. "
        "Yalnız verilen katalogdaki yetenekleri ve gözlenen referansları kullan. "
        "Yapılamayan hedef için boş steps döndür. Hedefi genişletme. "
        "Batch için sırayla düz adımlar, dependencies ve inputs boş; long için yalnız gerekli "
        "bağımlılıklar, bağımsız adımlar bağımsız kalsın. Her adım benzersiz 32 küçük hexadecimal "
        "karakterli UUID kimliği taşır. Değişmeyen adımın mevcut kimliğini koru. "
        "Yalnız long bir planda, başka adımdan girdi gerekiyorsa önce o adımın kimliğini "
        "dependencies listesine ekle, sonra inputs içinde aynı kimliği source_step_id olarak "
        "ve hedef argümanı argument_name olarak yaz. Bağlanan argümanı arguments içinde "
        "tekrar verme. Bağlama gerekmiyorsa inputs boş kalsın. Gözlenmeyen veri uydurma. "
        "Kabul ölçütü gözlenebilir olmalı. Kaynak listesi yalnız adaydır, izin değildir. "
        "retry_limit varsayılan 0, wait_limit_s pozitif. Yalnız JSON döndür: "
        '{"schema_version":1,"kind":"plan_proposal","payload":{"steps":['
        '{"step_id":"<32 hex>","action":{"capability_id":"<id>","arguments":[]},'
        '"description":"kısa adım","acceptance":"gözlenebilir sonuç","dependencies":[],"inputs":[],'
        '"resources":[],"retry_limit":0,"wait_limit_s":60}]}}'
    )
    references = tuple(ref for ref in decision.request.context + tuple(available_references)
                       if ref.kind not in ("goal", "goal_question"))
    # Prior plan proposals are context, not new user authority. Never include
    # accepted worker observations, source file contents or credentials here.
    previous = () if state.plan is None else tuple(
        asdict(step) for step in state.plan.steps
    )
    data = {"goal": state.intent, "task_shape": state.task_shape.value,
            "current_request": decision.request.text,
            "previous_steps": previous,
            "capabilities": [asdict(cap) for cap in capabilities],
            "observed_references": [asdict(ref) for ref in references]}
    call = ModelCall(decision.request, (
        ModelMessage(MessageRole.SYSTEM, system),
        ModelMessage(MessageRole.USER, json.dumps(data, ensure_ascii=False, allow_nan=False)),
    ), OutputMode.JSON, ModelClass.BRAIN)
    reply = await provider.generate(call, profile=profile, provider_id=route.provider_id,
                                    model_id=route.model_id, allow_alternative=allow_alternative,
                                    on_event=on_event)
    try:
        return decode_plan_proposal(reply.text, request=decision.request, goal=state.identity,
                                    version=state.version, plan_version=state.plan_version,
                                    lifecycle=state.lifecycle, shape=state.task_shape,
                                    hub=scoped_hub, expected_expert_id=decision.expert_id,
                                    expected_domain_id=decision.domain_id,
                                    available_references=tuple(available_references))
    except ValueError:
        raise PlanUnavailable("plan_contract_mismatch") from None
