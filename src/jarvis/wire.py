"""Versioned, strict JSON boundary for the shared contracts.

Inbound identity, reference scope and expected attempts come from trusted callers.
This is structural validation, not authentication, authorization or result acceptance.
Wire payloads may be private; never write them to diagnostics.
"""

from dataclasses import fields
from datetime import datetime
from enum import StrEnum
from types import NoneType, UnionType
from typing import TypeAliasType, Union, get_args, get_origin, get_type_hints
import json

from .capability import (
    ArgumentSpec, Capability, CapabilityCard, CapabilityHub, EffectKind, ValueKind,
)
from .decision import (
    ActionProposal, Argument, BrainDecision, DecisionKind, ExpertProposal,
    GoalRelation, LocalEffect, MemoryTarget, TaskShape,
)
from .planning import PlanProposal, PlanStep, StepInput, validate_catalog
from .request import (
    ContextReference, Request, RequestOrigin, RequestSource, UIInput, check_references,
    require_references, require_utc,
)
from .runtime import (
    Correlation, EffectState, EventStatus, GoalIdentity, GoalLifecycle, Progress, ResultStatus,
    ModelDiagnostic, ModelUsage, RuntimeEvent, RuntimeProblem, WorkerResult,
)


SCHEMA_VERSION = 1
# Model output order is semantic: resolve meaning before proposing a tool.
# Field membership and types still come from the canonical BrainDecision record.
BRAIN_PAYLOAD_ORDER = (
    "intent", "kind", "relation", "task_shape", "memory_question", "memory_target",
    "recall_context", "local_effect", "domain_id", "expert_id", "references",
    "missing_fields", "action", "plan_seed", "reply",
)
_MESSAGE_KINDS = {
    Request: "request",
    BrainDecision: "brain_decision",
    ExpertProposal: "expert_proposal",
    PlanProposal: "plan_proposal",
    WorkerResult: "worker_result",
    RuntimeEvent: "runtime_event",
    CapabilityCard: "capability_card",
    Capability: "capability_schema",
}
_RECORD_TYPES = frozenset((*_MESSAGE_KINDS, ContextReference, UIInput, Argument,
                          ActionProposal, ArgumentSpec, Correlation, GoalIdentity,
                          RuntimeProblem, Progress, ModelDiagnostic, ModelUsage, PlanStep, StepInput,
                          LocalEffect, MemoryTarget))


def brain_output_schema() -> dict:
    """Structural projection of the existing records for constrained decoding.

    No request IDs, current references, catalog data or user content enter this
    schema. The existing decoder and Core still own all semantic validation.
    """
    records = (BrainDecision, ContextReference, ActionProposal, Argument, LocalEffect, MemoryTarget)
    primitive = {str: "string", int: "integer", float: "number",
                 bool: "boolean", NoneType: "null"}

    def closed(properties):
        return {"type": "object", "properties": properties,
                "required": list(properties), "additionalProperties": False}

    def project(annotation):
        if isinstance(annotation, TypeAliasType):
            return project(annotation.__value__)
        if annotation in primitive:
            return {"type": primitive[annotation]}
        if isinstance(annotation, type) and issubclass(annotation, StrEnum):
            return {"type": "string", "enum": [item.value for item in annotation]}
        origin = get_origin(annotation)
        args = get_args(annotation)
        if origin in (UnionType, Union):
            # JSON numbers already include integers; avoid an overlapping
            # number/integer branch in the scalar ContractValue union.
            return {"anyOf": [project(item) for item in args
                              if not (item is int and float in args)]}
        if origin is tuple and len(args) == 2 and args[1] is Ellipsis:
            return {"type": "array", "items": project(args[0])}
        if annotation in records:
            hints = get_type_hints(annotation)
            names = tuple(item.name for item in fields(annotation)
                          if not (annotation is BrainDecision and item.name == "request"))
            if annotation is BrainDecision:
                if len(names) != len(BRAIN_PAYLOAD_ORDER) or set(names) != set(BRAIN_PAYLOAD_ORDER):
                    raise ValueError("Brain output order must cover the canonical fields")
                names = BRAIN_PAYLOAD_ORDER
            return closed({name: project(hints[name]) for name in names})
        raise ValueError("unsupported Brain schema annotation")

    return closed({"schema_version": {"type": "integer", "enum": [SCHEMA_VERSION]},
                   "kind": {"type": "string", "enum": [_MESSAGE_KINDS[BrainDecision]]},
                   "payload": project(BrainDecision)})


def _encode(value):
    if type(value) in _RECORD_TYPES:
        return {item.name: _encode(getattr(value, item.name)) for item in fields(value)}
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, datetime):
        require_utc(value)
        return value.isoformat()
    if type(value) is tuple:
        return [_encode(item) for item in value]
    if type(value) in (str, int, float, bool, type(None)):
        return value
    raise ValueError("unsupported contract value")


def encode_message(message) -> str:
    """Encode known records only; model proposals carry request id, not a new Request."""
    kind = _MESSAGE_KINDS.get(type(message))
    if kind is None:
        raise ValueError("unsupported contract message")
    if type(message) in (BrainDecision, ExpertProposal):
        payload = {item.name: _encode(getattr(message, item.name))
                   for item in fields(message) if item.name != "request"}
        payload["request_id"] = message.request.request_id
    else:
        payload = _encode(message)
    return json.dumps({"schema_version": SCHEMA_VERSION, "kind": kind, "payload": payload},
                      ensure_ascii=True, allow_nan=False, separators=(",", ":"))


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_):
    raise ValueError("invalid JSON constant")


class ContractFieldsError(ValueError):
    """Structural diagnostics contain only trusted field names and an extra count."""

    def __init__(self, value, expected, *, optional=()):
        super().__init__("unexpected or missing contract fields")
        self.missing = tuple(sorted(set(expected) - set(value))) if type(value) is dict else ()
        self.extra_count = len(set(value) - set(expected) - set(optional)) if type(value) is dict else 0
        self.object_required = type(value) is not dict


def _object(value, names):
    expected = set(names)
    if type(value) is not dict or set(value) != expected:
        raise ContractFieldsError(value, expected)
    return value


def _payload(raw: str, kind: str) -> dict:
    if type(raw) is not str:
        raise ValueError("JSON text required")
    try:
        envelope = json.loads(raw, object_pairs_hook=_unique_object,
                              parse_constant=_reject_constant)
    except (ValueError, RecursionError, OverflowError):
        raise ValueError("invalid JSON message") from None
    _object(envelope, ("schema_version", "kind", "payload"))
    if (type(envelope["schema_version"]) is not int
            or envelope["schema_version"] != SCHEMA_VERSION
            or type(envelope["kind"]) is not str or envelope["kind"] != kind):
        raise ValueError("wrong contract version or kind")
    payload = envelope["payload"]
    if type(payload) is not dict:
        raise ValueError("contract payload object required")
    return payload


def _record(cls, raw_record, **converters):
    data = _object(raw_record, (item.name for item in fields(cls)))
    return cls(**{name: converters[name](item) if name in converters else item
                  for name, item in data.items()})


def _enum(cls, value):
    if type(value) is not str:
        raise ValueError("invalid enum")
    try:
        return cls(value)
    except ValueError:
        raise ValueError("invalid enum") from None


def _optional(convert):
    return lambda value: None if value is None else convert(value)


def _array(value, convert):
    if type(value) is not list:
        raise ValueError("contract array required")
    return tuple(convert(item) for item in value)


def _timestamp(value):
    if type(value) is not str:
        raise ValueError("invalid timestamp")
    try:
        result = datetime.fromisoformat(value)
        require_utc(result)
    except (ValueError, OverflowError):
        raise ValueError("invalid UTC timestamp") from None
    return result


def _reference(value):
    return _record(ContextReference, value)


def _references(value):
    try:
        return _array(value, _reference)
    except ValueError:
        raise ValueError('references: her öğe yalnız "kind" ve "reference_id" içermeli.') from None


def _value(value):
    return _reference(value) if type(value) is dict else value


def _argument(value):
    return _record(Argument, value, value=_value)


def _action(value):
    return _record(ActionProposal, value, arguments=lambda items: _array(items, _argument))


def _proposal_payload(raw, kind, cls, request):
    if not isinstance(request, Request):
        raise ValueError("trusted request required")
    names = [item.name for item in fields(cls) if item.name != "request"]
    payload = _payload(raw, kind)
    if cls is BrainDecision and type(payload) is dict:
        payload = {"local_effect": None, "recall_context": False, "memory_target": None, "plan_seed": None, **payload}
    # Correlation is the trusted caller's binding, not model evidence: an echoed id
    # is optional, and a wrong one is still rejected instead of being rewritten.
    expected = set(names)
    got = set(payload)
    if got not in (expected, expected | {"request_id"}):
        raise ContractFieldsError(payload, expected, optional=("request_id",))
    data = dict(payload)
    if "request_id" in data:
        if type(data["request_id"]) is not str or data.pop("request_id") != request.request_id:
            raise ValueError("request correlation mismatch")
    data["request"] = request
    return data


def _available(request, extra):
    require_references(extra)
    return request.context + extra


def _validate_action(action, hub, references):
    entry = hub.validate(action)
    # Goal references are control targets, not domain resource arguments.
    check_references(tuple(arg.value for arg in action.arguments
                           if isinstance(arg.value, ContextReference)),
                     tuple(ref for ref in references if ref.kind not in ("goal", "goal_question")))
    return entry


def decode_request(raw: str, *, origin: RequestOrigin) -> Request:
    if not isinstance(origin, RequestOrigin):
        raise ValueError("trusted origin required")
    request = _record(Request, _payload(raw, "request"),
                      source=lambda value: _enum(RequestSource, value),
                      created_at=_timestamp,
                      ui=_optional(lambda value: _record(UIInput, value)),
                      context=_references)
    return origin.check(request)


def decode_brain_decision(raw: str, *, request: Request, hub: CapabilityHub,
                          available_references: tuple[ContextReference, ...] = ()) -> BrainDecision:
    if not isinstance(hub, CapabilityHub):
        raise ValueError("trusted catalog required")
    data = _proposal_payload(raw, "brain_decision", BrainDecision, request)
    decision = _record(
        BrainDecision, data,
        kind=lambda value: _enum(DecisionKind, value),
        relation=_optional(lambda value: _enum(GoalRelation, value)),
        task_shape=_optional(lambda value: _enum(TaskShape, value)),
        references=_references, missing_fields=lambda value: _array(value, lambda item: item),
        action=_optional(_action),
        plan_seed=_optional(_action),
        local_effect=_optional(lambda value: _record(LocalEffect, value)),
        memory_target=_optional(lambda value: _record(MemoryTarget, value)),
    )
    known = _available(request, available_references)
    check_references(decision.references, known)
    if decision.kind is DecisionKind.TASK and decision.relation in (
            GoalRelation.PAUSE, GoalRelation.RESUME, GoalRelation.CANCEL):
        targets = sum(ref.kind == "goal" for ref in decision.references)
        missing_goal = "goal" in decision.missing_fields
        if not ((targets == 1 and not missing_goal) or (targets == 0 and missing_goal)):
            raise ValueError('Tek gözlenen goal referansı ya da missing_fields=["goal"] gerekli.')
    if decision.domain_id is not None or decision.expert_id is not None:
        if not any((decision.domain_id is None or card.domain_id == decision.domain_id)
                   and (decision.expert_id is None or card.expert_id == decision.expert_id)
                   for card in hub.cards()):
            raise ValueError("unknown domain or expert")
    action = decision.action if decision.plan_seed is None else decision.plan_seed
    if action is not None:
        entry = _validate_action(action, hub, known)
        if ((decision.domain_id is not None and decision.domain_id != entry.domain_id)
                or (decision.expert_id is not None and decision.expert_id != entry.expert_id)):
            raise ValueError("action domain or expert mismatch")
    return decision


def decode_expert_proposal(raw: str, *, request: Request, hub: CapabilityHub,
                           expected_expert_id: str,
                           available_references: tuple[ContextReference, ...] = ()) -> ExpertProposal:
    if not isinstance(hub, CapabilityHub):
        raise ValueError("trusted catalog required")
    data = _proposal_payload(raw, "expert_proposal", ExpertProposal, request)
    proposal = _record(ExpertProposal, data, action=_action, evidence=_references)
    if proposal.expert_id != expected_expert_id:
        raise ValueError("expert identity mismatch")
    known = _available(request, available_references)
    check_references(proposal.evidence, known)
    entry = _validate_action(proposal.action, hub, known)
    if entry.expert_id != proposal.expert_id:
        raise ValueError("capability owner mismatch")
    return proposal


def _plan_step(value):
    return _record(PlanStep, value, action=_action,
                   dependencies=lambda items: _array(items, lambda item: item),
                   inputs=lambda items: _array(items, lambda item: _record(StepInput, item)),
                   resources=lambda items: _array(items, lambda item: item))


def decode_plan_record(value) -> PlanProposal:
    """Strict record decoding for Core-owned persisted state; never authorizes work."""
    return _record(PlanProposal, value,
                   goal=lambda data: _record(GoalIdentity, data),
                   shape=lambda data: _enum(TaskShape, data),
                   steps=lambda items: _array(items, _plan_step))


def decode_plan_proposal(raw: str, *, request: Request, goal: GoalIdentity,
                         version: int, plan_version: int, lifecycle: GoalLifecycle,
                         shape: TaskShape, hub: CapabilityHub,
                         expected_expert_id: str | None = None,
                         expected_domain_id: str | None = None,
                         available_references: tuple[ContextReference, ...] = ()) -> PlanProposal:
    """Decode against caller-owned snapshot and shape; never install or dispatch.

    A model can omit echoed identity metadata. If supplied, it must match the
    trusted request and snapshot exactly; only the typed steps are its proposal.
    """
    if (not isinstance(request, Request) or not isinstance(goal, GoalIdentity)
            or type(version) is not int or type(plan_version) is not int
            or not isinstance(shape, TaskShape) or not isinstance(hub, CapabilityHub)):
        raise ValueError("trusted plan context required")
    payload = _payload(raw, "plan_proposal")
    if type(payload) is not dict or "steps" not in payload:
        raise ValueError("invalid plan payload")
    bound = {"goal": _encode(goal), "base_version": version,
             "base_plan_version": plan_version, "request_id": request.request_id,
             "shape": shape.value}
    if set(payload) - (bound.keys() | {"steps"}):
        raise ValueError("unexpected plan fields")
    for key, expected in bound.items():
        if key in payload and (type(payload[key]) is not type(expected)
                               or payload[key] != expected):
            raise ValueError("plan correlation mismatch")
    proposal = decode_plan_record({**bound, "steps": payload["steps"]})
    if not proposal.matches_snapshot(goal, version, plan_version, lifecycle, request):
        raise ValueError("plan snapshot mismatch")
    validate_catalog(proposal, hub,
                     available_references=_available(request, available_references),
                     expected_expert_id=expected_expert_id,
                     expected_domain_id=expected_domain_id)
    return proposal


def _correlation(value):
    return _record(Correlation, value,
                   goal=_optional(lambda goal: _record(GoalIdentity, goal)))


def _problem(value):
    return _record(RuntimeProblem, value)


def decode_worker_result(raw: str, *, expected: Correlation, capability: Capability,
                         proposal: ActionProposal,
                         available_references: tuple[ContextReference, ...] = ()) -> WorkerResult:
    if (not isinstance(expected, Correlation) or not isinstance(capability, Capability)
            or not isinstance(proposal, ActionProposal)
            or proposal.capability_id != capability.capability_id):
        raise ValueError("trusted execution identity required")
    result = _record(
        WorkerResult, _payload(raw, "worker_result"), correlation=_correlation,
        status=lambda value: _enum(ResultStatus, value),
        effect=lambda value: _enum(EffectState, value),
        value=_value, evidence=_references, problem=_optional(_problem),
        arguments=lambda value: _array(value, _argument),
    )
    if not result.matches_execution(expected, proposal):
        raise ValueError("worker execution identity mismatch")
    check_references(result.evidence, available_references)
    if isinstance(result.value, ContextReference):
        check_references((result.value,), available_references)
    if result.status in (ResultStatus.SUCCEEDED, ResultStatus.PARTIAL):
        if not result.matches_value_kind(capability.result_kind):
            raise ValueError("worker result type mismatch")
    if capability.effect_kind is EffectKind.READ_ONLY and result.effect is not EffectState.NONE:
        raise ValueError("read-only capability cannot report an effect")
    return result


def decode_runtime_event(raw: str, *, expected: Correlation,
                         expected_source: RequestSource | None = None) -> RuntimeEvent:
    if not isinstance(expected, Correlation) or (
            expected_source is not None and not isinstance(expected_source, RequestSource)):
        raise ValueError("trusted event identity required")
    event = _record(
        RuntimeEvent, _payload(raw, "runtime_event"), correlation=_correlation,
        timestamp=_timestamp, status=lambda value: _enum(EventStatus, value),
        source=_optional(lambda value: _enum(RequestSource, value)),
        problem=_optional(_problem), progress=_optional(lambda value: _record(Progress, value)),
        model=_optional(lambda value: _record(ModelDiagnostic, value,
                         usage=_optional(lambda data: _record(ModelUsage, data)))),
    )
    if event.correlation != expected or event.source is not expected_source:
        raise ValueError("event identity mismatch")
    return event
