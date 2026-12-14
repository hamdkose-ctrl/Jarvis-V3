"""Explicit live 09 acceptance probe; synthetic data only, never a CI model call.

Uses the selected existing provider, Brain, Core, catalog and Worker boundary.
Only a known read-only fixture chain is exercised. No scheduler or external effects.
"""
import argparse
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

from jarvis.brain import BrainContractError, decide
from jarvis.capability import ArgumentSpec, Capability, CapabilityHub, EffectKind, Support, ValueKind
from jarvis.catalog import Catalog, CatalogEntry
from jarvis.context import build_context
from jarvis.core import Authorization
from jarvis.core_goals import GoalConflict, GoalCore, GoalResolution, describe_resolution
from jarvis.decision import DecisionKind, GoalRelation, TaskShape
from jarvis.memory import Memory
from jarvis.paths import ProfilePaths, development_profile
from jarvis.plan_model import PlanUnavailable, propose_plan
from jarvis.provider import ModelClass, ProviderError
from jarvis.provider_catalog import provider_hub
from jarvis.request import ContextReference, RequestOrigin, RequestSource
from jarvis.runtime import Correlation, EffectState, ResultStatus
from jarvis.worker import Receipt, WorkerResult, execute


def fixture_read_input(request, action):
    from jarvis.core import Instruction

    if action.capability_id in {"fixture.read", "fixture.multiply", "fixture.render"}:
        return Instruction(request, action)
    return None


def fixture_catalog():
    caps = (
        Capability("fixture.read", "fixture", "fixture", "Test kaydından sayı oku",
                   Support.SUPPORTED, (), ValueKind.INTEGER, EffectKind.READ_ONLY),
        Capability("fixture.multiply", "fixture", "fixture", "Sayıyı çarp",
                   Support.SUPPORTED, (ArgumentSpec("value", ValueKind.INTEGER),
                                       ArgumentSpec("factor", ValueKind.INTEGER)),
                   ValueKind.INTEGER, EffectKind.READ_ONLY),
        Capability("fixture.render", "fixture", "fixture", "Sayıyı sonuç metnine dönüştür",
                   Support.SUPPORTED, (ArgumentSpec("value", ValueKind.INTEGER),),
                   ValueKind.TEXT, EffectKind.READ_ONLY),
    )
    return Catalog(CapabilityHub(caps), tuple(CatalogEntry(c.capability_id, c.summary, c.summary)
                                               for c in caps), read_input=fixture_read_input)


def expected_chain(plan, factor):
    """Independent semantic check: exact requested operations and actual data flow."""
    steps = {step.action.capability_id: step for step in plan.steps}
    if (plan.shape is not TaskShape.LONG or len(plan.steps) != 3
            or set(steps) != {"fixture.read", "fixture.multiply", "fixture.render"}):
        return None
    read, calc, render = (steps[key] for key in ("fixture.read", "fixture.multiply", "fixture.render"))
    if read.dependencies or read.inputs or read.action.arguments:
        return None
    args = calc.action.arguments
    if (len(args) != 1 or args[0].name != "factor" or type(args[0].value) is not int
            or args[0].value != factor or render.action.arguments):
        return None
    for step, upstream in ((calc, read), (render, calc)):
        if (step.dependencies != (upstream.step_id,) or len(step.inputs) != 1
                or step.inputs[0].argument_name != "value"
                or step.inputs[0].source_step_id != upstream.step_id):
            return None
    return read, calc, render


def fixture_result(auth, correlation, observed):
    return WorkerResult(correlation, auth.capability.capability_id, ResultStatus.SUCCEEDED,
                        EffectState.NONE, value=observed,
                        evidence=(ContextReference("fixture_observation", correlation.attempt_id),),
                        arguments=auth.proposal.arguments)


class FixtureReader:
    def __init__(self, path):
        self.path = path
        self.read_calls = 0

    async def run(self, auth, *, correlation):
        self.read_calls += 1
        return fixture_result(auth, correlation, int(self.path.read_text(encoding="utf-8")))

    def verify_observation(self, auth, observed, evidence):
        return (auth.capability.capability_id == "fixture.read" and bool(evidence)
                and type(observed) is int and int(self.path.read_text(encoding="utf-8")) == observed)

    def accept(self, auth, result):
        return self.verify_observation(auth, result.value, result.evidence)


class FixtureCalculator:
    @staticmethod
    def value(auth):
        args = {arg.name: arg.value for arg in auth.proposal.arguments}
        return args["value"] * args["factor"]

    async def run(self, auth, *, correlation):
        return fixture_result(auth, correlation, self.value(auth))

    def accept(self, auth, result):
        return result.value == self.value(auth)


class FixtureRenderer:
    @staticmethod
    def value(auth):
        return f"Sonuç: {auth.proposal.arguments[0].value}"

    async def run(self, auth, *, correlation):
        return fixture_result(auth, correlation, self.value(auth))

    def accept(self, auth, result):
        return result.value == self.value(auth)


async def run_case(provider, credential_profile, route):
    started = perf_counter()
    checks = {}
    report = {"checks": checks, "outcome": "failed"}
    with TemporaryDirectory() as root:
        path = Path(root) / "number.txt"
        path.write_text("21", encoding="utf-8")
        profile = ProfilePaths(Path(root) / credential_profile.root.name)
        core, memory = GoalCore(profile), Memory(profile)
        now = datetime.now(timezone.utc)
        conversation = memory.create_conversation(now)
        session = uuid4().hex
        catalog = fixture_catalog()
        reader = FixtureReader(path)
        workers = {"fixture.read": reader, "fixture.multiply": FixtureCalculator(),
                   "fixture.render": FixtureRenderer()}
        verifiers = {key: worker.accept for key, worker in workers.items()}

        async def turn(text, expected_relation, previous=None):
            origin = RequestOrigin(session, "local", profile.root.name, RequestSource.TEXT,
                                   () if previous is None else (previous.card.reference,))
            request = origin.create(uuid4().hex, datetime.now(timezone.utc), text=text)
            memory.record_request(conversation, request, origin=origin)
            observation = core.observe(conversation, request, origin=origin)
            cards = observation.cards
            origin = replace(origin, available_references=tuple(
                dict.fromkeys(origin.available_references + tuple(
                    item.reference for item in cards + observation.questions))))
            context = build_context(memory, conversation, request, origin=origin, goal_cards=cards,
                                    goal_questions=observation.questions, more_goal_cards=observation.more)
            decision = (await decide(provider, credential_profile, context, catalog, route=route)).decision
            if (decision.kind is not DecisionKind.TASK or decision.relation is not expected_relation
                    or decision.missing_fields
                    or (previous is None and decision.task_shape is not TaskShape.LONG)
                    or (previous is not None and decision.references != (previous.card.reference,))):
                raise PlanUnavailable("brain_goal_mismatch")
            resolved = core.resolve(decision, conversation, origin=origin, cards=cards,
                                    observation=observation)
            if resolved.state is None:
                raise GoalConflict("goal_not_resolved")
            candidate = await propose_plan(provider, credential_profile, resolved.state, decision, catalog,
                                           route=route, available_references=origin.available_references)
            chain = expected_chain(candidate, 2 if previous is None else 3)
            if chain is None:
                raise PlanUnavailable("chain_mismatch")
            if previous is not None and chain[0].step_id != previous.current_plan.steps[
                    next(i for i, step in enumerate(previous.current_plan.steps)
                         if step.action.capability_id == "fixture.read")].step_id:
                raise PlanUnavailable("read_identity_changed")
            installed = core.install_plan(candidate, request, conversation, origin=origin, catalog=catalog,
                                          expected_expert_id=decision.expert_id,
                                          expected_domain_id=decision.domain_id, workers=workers)
            memory.record_reply(conversation, request.request_id,
                                describe_resolution(GoalResolution(state=installed)),
                                provider_id=route.provider_id, model_id=route.model_id,
                                created_at=datetime.now(timezone.utc))
            return installed, request, origin, chain

        async def observe(state, request, origin, step):
            trace = Correlation.from_request(request, goal=state.identity, plan_version=state.plan_version,
                                            step_id=step.step_id, attempt_id=uuid4().hex)
            verdict = core.authorize_plan_step(trace, request, conversation, origin=origin, catalog=catalog)
            if not isinstance(verdict, Authorization):
                raise GoalConflict("worker_not_authorized")
            receipt = await execute(verdict, workers, verdict.scope, verifiers=verifiers,
                revalidate_plan=lambda auth: core.revalidate_plan_authorization(
                    auth, conversation, origin=origin, catalog=catalog))
            if not isinstance(receipt, Receipt):
                raise GoalConflict("worker_receipt_missing")
            return core.record_plan_receipt(receipt, conversation, origin=origin, catalog=catalog)

        try:
            first, request, origin, chain = await turn(
                "Test kaydındaki sayıyı oku, iki katını hesapla ve sonuç metni olarak sun.",
                GoalRelation.NEW)
            checks["initial_chain"] = True
            observed = await observe(first, request, origin, chain[0])
            prior = next(s for s in observed.steps if s.step_id == chain[0].step_id)
            checks["actual_read"] = prior.observed == 21 and bool(prior.evidence)
            changed, req2, origin2, chain2 = await turn(
                "Az önceki hesabı değiştir, okuduğun sayının üç katını hesapla ve sonuç metni olarak sun.",
                GoalRelation.CHANGE, observed)
            checks["revision_chain"] = True
            retained = next(s for s in changed.steps if s.step_id == chain2[0].step_id)
            checks["preserved_evidence"] = retained == prior and changed.progress.completed == 1
            if not checks["preserved_evidence"]:
                raise GoalConflict("valid_evidence_not_reused")
            try:
                old_trace = Correlation.from_request(request, goal=observed.identity,
                    plan_version=observed.plan_version, step_id=chain[1].step_id, attempt_id=uuid4().hex)
                core.authorize_plan_step(old_trace, request, conversation, origin=origin, catalog=catalog)
            except GoalConflict:
                checks["stale_plan_rejected"] = True
            else:
                checks["stale_plan_rejected"] = False
                raise GoalConflict("stale_plan_allowed")
            changed = await observe(changed, req2, origin2, chain2[1])
            changed = await observe(changed, req2, origin2, chain2[2])
            final = next(s for s in changed.steps if s.step_id == chain2[2].step_id)
            checks["real_output"] = final.observed == "Sonuç: 63" and changed.progress.completed == 3
            checks["read_executed_once"] = reader.read_calls == 1
            report["outcome"] = "ok" if all(checks.values()) else "failed"
        except ProviderError as error:
            report.update(outcome="unmeasured", reason=error.problem.value)
        except BrainContractError:
            report.update(reason="brain_contract_mismatch")
        except (PlanUnavailable, GoalConflict) as error:
            report.update(reason=str(error))
        except (ValueError, OSError):
            report.update(reason="fixture_or_contract_error")
    report["elapsed_ms"] = round((perf_counter() - started) * 1000)
    return report


async def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    profile = development_profile()
    provider = provider_hub()
    route = provider.route_for(ModelClass.BRAIN, provider_id=args.provider, model_id=args.model)
    result = await run_case(provider, profile, route)
    report = {"provider": route.provider_id, "model": route.model_id,
              "measured_at": datetime.now(timezone.utc).isoformat(), **result}
    data = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(data + "\n", encoding="utf-8")
    print(data)
    return 0 if result["outcome"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
