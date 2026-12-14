"""Stage 09 plan proposals: data and structural checks, never execution authority.

The Brain owns TaskShape. Direct actions retain the existing ActionProposal path;
a batch is a flat ordered collection. Only dependent long work needs a DAG.
Core must validate a proposal against its live goal/version, scope and catalog,
accept results and persist the approved plan through the stage 08 state owner.
"""

from dataclasses import dataclass, field

from .capability import CapabilityHub, Support, ValueKind
from .decision import ActionProposal, Argument, ContractValue, TaskShape
from .request import ContextReference, Request, check_references, require_identifier, require_text
from .runtime import GoalIdentity, GoalLifecycle


@dataclass(frozen=True, slots=True)
class StepInput:
    """Bind one argument to the sole typed output of an upstream step."""

    argument_name: str
    source_step_id: str

    def __post_init__(self):
        require_text(self.argument_name, "input argument")
        require_identifier(self.source_step_id, "input source step")


@dataclass(frozen=True, slots=True)
class PlanStep:
    step_id: str
    action: ActionProposal = field(repr=False)
    description: str = field(repr=False)
    acceptance: str = field(repr=False)
    dependencies: tuple[str, ...] = ()
    inputs: tuple[StepInput, ...] = ()
    resources: tuple[str, ...] = field(default=(), repr=False)
    retry_limit: int = 0
    wait_limit_s: int = 60

    def __post_init__(self):
        require_identifier(self.step_id, "step id")
        if not isinstance(self.action, ActionProposal):
            raise ValueError("invalid step action")
        require_text(self.description, "step description")
        require_text(self.acceptance, "acceptance criterion")
        for values, name, validator in (
            (self.dependencies, "dependency", require_identifier),
            (self.resources, "resource", require_text),
        ):
            if type(values) is not tuple:
                raise ValueError("invalid " + name)
            for value in values:
                validator(value, name)
            if len(set(values)) != len(values):
                raise ValueError("duplicate " + name)
        if self.step_id in self.dependencies:
            raise ValueError("self dependency")
        if type(self.inputs) is not tuple or not all(
            isinstance(binding, StepInput) for binding in self.inputs
        ):
            raise ValueError("invalid input bindings")
        names = [arg.name for arg in self.action.arguments] + [
            binding.argument_name for binding in self.inputs
        ]
        if len(set(names)) != len(names):
            raise ValueError("duplicate step argument")
        if any(binding.source_step_id not in self.dependencies for binding in self.inputs):
            raise ValueError("input source must be a declared dependency")
        if type(self.retry_limit) is not int or self.retry_limit < 0:
            raise ValueError("invalid retry limit")
        if type(self.wait_limit_s) is not int or self.wait_limit_s <= 0:
            raise ValueError("invalid wait limit")

    def bind_action(self, dependency_outputs: dict[str, ContractValue]) -> ActionProposal:
        """Construct a proposal, not a grant; Core must supply accepted outputs only."""
        if any(step_id not in dependency_outputs for step_id in self.dependencies):
            raise ValueError("missing dependency output")
        return ActionProposal(self.action.capability_id, self.action.arguments + tuple(
            Argument(binding.argument_name, dependency_outputs[binding.source_step_id])
            for binding in self.inputs
        ))


@dataclass(frozen=True, slots=True)
class PlanProposal:
    """A candidate tied to the Core snapshot it was prepared against.

    base_version and base_plan_version are the observed GoalState CAS and plan
    versions, not allocated versions. The Core reducer alone installs plans.
    """

    goal: GoalIdentity = field(repr=False)
    base_version: int
    shape: TaskShape
    request_id: str
    base_plan_version: int = 1
    steps: tuple[PlanStep, ...] = field(default=(), repr=False)

    def __post_init__(self):
        if not isinstance(self.goal, GoalIdentity):
            raise ValueError("invalid plan goal")
        require_identifier(self.request_id, "plan request id")
        if (type(self.base_version) is not int or self.base_version < 1
                or type(self.base_plan_version) is not int
                or not 1 <= self.base_plan_version <= self.base_version):
            raise ValueError("invalid base version")
        if type(self.steps) is not tuple or not all(
            isinstance(step, PlanStep) for step in self.steps
        ):
            raise ValueError("invalid plan steps")
        if not self.steps or len({step.step_id for step in self.steps}) != len(self.steps):
            raise ValueError("empty plan or duplicate step id")
        if self.shape is TaskShape.BATCH:
            if any(step.dependencies or step.inputs for step in self.steps):
                raise ValueError("batch requires only flat actions")
        elif self.shape is TaskShape.LONG:
            self.dependency_layers()
        else:
            raise ValueError("direct and scheduled tasks do not use this proposal")

    def matches_snapshot(self, goal: GoalIdentity, version: int,
                         plan_version: int, lifecycle: GoalLifecycle, request: Request) -> bool:
        """Pure precondition; Core must check again within its own CAS transaction."""
        return (isinstance(request, Request) and self.request_id == request.request_id
                and (self.goal.owner_id, self.goal.profile_id) == (request.owner_id, request.profile_id)
                and isinstance(goal, GoalIdentity) and type(version) is int
                and type(plan_version) is int and self.goal == goal
                and self.base_version == version and self.base_plan_version == plan_version
                and isinstance(lifecycle, GoalLifecycle)
                and lifecycle in (GoalLifecycle.CREATED, GoalLifecycle.RUNNING))

    def dependency_layers(self) -> tuple[tuple[str, ...], ...]:
        """Structural topological layers, not a runtime readiness decision."""
        if self.shape is not TaskShape.LONG:
            raise ValueError("only a long plan has dependency layers")
        remaining = {step.step_id: set(step.dependencies) for step in self.steps}
        if len(remaining) != len(self.steps):
            raise ValueError("duplicate step id")
        known = set(remaining)
        if any(not deps <= known for deps in remaining.values()):
            raise ValueError("unknown dependency")
        layers = []
        while remaining:
            layer = tuple(key for key, deps in remaining.items() if not deps)
            if not layer:
                raise ValueError("dependency cycle")
            layers.append(layer)
            for key in layer:
                del remaining[key]
            for deps in remaining.values():
                deps.difference_update(layer)
        return tuple(layers)


def validate_catalog(proposal: PlanProposal, hub: CapabilityHub, *,
                     available_references: tuple[ContextReference, ...] = (),
                     expected_expert_id: str | None = None,
                     expected_domain_id: str | None = None) -> None:
    """Structural catalog check, including upstream output/argument compatibility."""
    if not isinstance(proposal, PlanProposal) or not isinstance(hub, CapabilityHub):
        raise ValueError("invalid plan or catalog")
    if expected_expert_id is not None:
        require_text(expected_expert_id, "expected expert id")
    if expected_domain_id is not None:
        require_text(expected_domain_id, "expected domain id")
    available_references = tuple(ref for ref in available_references if ref.kind not in ("goal", "goal_question"))
    for step in proposal.steps:
        capability = hub.get(step.action.capability_id)
        if expected_expert_id is not None and capability.expert_id != expected_expert_id:
            raise ValueError("capability owner mismatch")
        if expected_domain_id is not None and capability.domain_id != expected_domain_id:
            raise ValueError("capability domain mismatch")
        check_references(tuple(arg.value for arg in step.action.arguments
                               if isinstance(arg.value, ContextReference)), available_references)
    if proposal.shape is TaskShape.BATCH:
        for step in proposal.steps:
            hub.validate(step.action)
        return
    by_id = {step.step_id: hub.get(step.action.capability_id) for step in proposal.steps}
    for step in proposal.steps:
        capability = by_id[step.step_id]
        if capability.support is not Support.SUPPORTED:
            raise ValueError("unsupported capability")
        schema = {spec.name: spec for spec in capability.arguments}
        provided = {arg.name for arg in step.action.arguments}
        provided.update(binding.argument_name for binding in step.inputs)
        if provided - schema.keys():
            raise ValueError("unknown argument")
        if any(spec.required and name not in provided for name, spec in schema.items()):
            raise ValueError("missing required argument")
        if any(not schema[arg.name].accepts(arg) for arg in step.action.arguments):
            raise ValueError("argument type mismatch")
        for binding in step.inputs:
            output = by_id[binding.source_step_id].result_kind
            required = schema[binding.argument_name].kind
            if output is not required and not (
                output is ValueKind.INTEGER and required is ValueKind.NUMBER
            ):
                raise ValueError("dependency output type mismatch")
            # Reference-kind constraints require the actual accepted output at
            # bind time; Core uses the same hub.validate on the bound action.


def _same_step(old: PlanStep, new: PlanStep) -> bool:
    # Python considers True == 1 and 1 == 1.0. Preserve the contract's types.
    return (old.action.capability_id == new.action.capability_id
            and old.action.matches_arguments(new.action.arguments)
            and old.dependencies == new.dependencies
            and old.inputs == new.inputs
            and old.resources == new.resources
            and old.acceptance == new.acceptance)


def reusable_step_candidates(previous: PlanProposal, proposed: PlanProposal,
                             accepted_step_ids: tuple[str, ...]) -> tuple[str, ...]:
    """Find structurally unchanged dependency-closed steps for Core review.

    The caller must obtain accepted ids/evidence from the existing GoalState.
    This does not authorize reuse, migrate evidence, mark a step complete or
    make a changed/unknown external effect safe to retry.
    """
    if (previous.shape is not proposed.shape or previous.goal != proposed.goal
            or proposed.base_version <= previous.base_version
            or proposed.base_plan_version < previous.base_plan_version):
        raise ValueError("incompatible revision")
    if type(accepted_step_ids) is not tuple:
        raise ValueError("invalid accepted step ids")
    for step_id in accepted_step_ids:
        require_identifier(step_id, "accepted step id")
    old = {step.step_id: step for step in previous.steps}
    new = {step.step_id: step for step in proposed.steps}
    accepted = set(accepted_step_ids)
    if len(accepted) != len(accepted_step_ids) or not accepted <= old.keys():
        raise ValueError("unknown or duplicate accepted step")
    if proposed.shape is TaskShape.BATCH:
        # Preserve only the accepted identical prefix. Reordering a batch may
        # change the meaning of even a byte-identical later action.
        prefix = []
        for old_step, new_step in zip(previous.steps, proposed.steps):
            if (old_step.step_id != new_step.step_id or old_step.step_id not in accepted
                    or not _same_step(old_step, new_step)):
                break
            prefix.append(old_step.step_id)
        return tuple(prefix)
    reusable = {}
    for layer in proposed.dependency_layers():
        for key in layer:
            step = new[key]
            if (key in accepted and _same_step(old[key], step)
                    and all(dep in reusable for dep in step.dependencies)):
                reusable[key] = None
    return tuple(reusable)


def describe_plan(proposal: PlanProposal) -> str:
    """Preview only: never present a proposed plan as completed work."""
    if proposal.shape is TaskShape.BATCH:
        return "Önerilen işlem grubu: " + ", ".join(
            step.description for step in proposal.steps
        )
    by_id = {step.step_id: step for step in proposal.steps}
    return "Önerilen plan: " + " → ".join(
        " / ".join(by_id[key].description for key in layer)
        for layer in proposal.dependency_layers()
    )
