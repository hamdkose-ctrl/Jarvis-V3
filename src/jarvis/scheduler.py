"""Stage 10: readiness and process-local resource reservations.

Core's persisted GoalState is the only task truth. A candidate or reservation
does NOT authorize execution. Core must atomically claim a current step and
accept results; the eventual Worker adapter must check the fence at the effect
boundary. Expiry/revocation never proves that an underlying worker stopped.
"""

import asyncio
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field, replace
from math import isfinite
from threading import Event, Lock, RLock, Thread
from time import monotonic
from uuid import uuid4

from .core_goals import GoalConflict, GoalCore, GoalState, RUNNABLE, TERMINAL
from .core import Instruction
from .decision import ActionProposal, Argument, TaskShape
from .planning import StepInput
from .request import Request, RequestOrigin, RequestSource, require_identifier, require_text
from .runtime import Correlation, GoalIdentity, GoalLifecycle


_DESKTOP_RESOURCE = ("windows:desktop",)
_DEFAULT_STEP_DEADLINE_S = 60


class _PlanStartRejected(GoalConflict):
    """A current, scoped Core snapshot proves this driver cannot start."""

    def __init__(self, state, reason):
        super().__init__(reason)
        self.state = state


@dataclass(frozen=True, slots=True)
class ReadyCandidate:
    goal: GoalIdentity
    version: int
    plan_version: int
    step_id: str


def ready_candidates(state: GoalState) -> tuple[ReadyCandidate, ...]:
    """Read only the accepted plan and state; never mark work started."""
    if not isinstance(state, GoalState):
        raise ValueError("Core goal snapshot required")
    plan = state.current_plan
    if state.lifecycle not in RUNNABLE or plan is None:
        return ()
    status = {step.step_id: step.lifecycle for step in state.steps}
    ready = []
    for step in plan.steps:
        lifecycle = status[step.step_id]
        if plan.shape is TaskShape.BATCH:
            # A batch preserves the accepted order, not a parallel DAG.
            if lifecycle is GoalLifecycle.SUCCEEDED:
                continue
            if lifecycle is GoalLifecycle.CREATED:
                ready.append(step.step_id)
            break
        if lifecycle is GoalLifecycle.CREATED and all(
                status[dep] is GoalLifecycle.SUCCEEDED for dep in step.dependencies):
            ready.append(step.step_id)
    return tuple(ReadyCandidate(state.identity, state.version, state.plan_version, key)
                 for key in ready)


def candidate_current(candidate: ReadyCandidate, state: GoalState) -> bool:
    """Recheck after scanning, before claiming in Core's transaction."""
    return isinstance(candidate, ReadyCandidate) and candidate in ready_candidates(state)


@dataclass(frozen=True, slots=True)
class CapacityDemand:
    """Quantity in the unit agreed by the real resource adapter, not a RAM cap."""
    resource: str
    amount: int

    def __post_init__(self):
        require_text(self.resource, "capacity resource")
        if type(self.amount) is not int or self.amount <= 0:
            raise ValueError("invalid capacity quantity")


@dataclass(frozen=True, slots=True)
class ModelLoadAdmission:
    cpu_threads: int
    release: Callable[[], bool]


def _quantities(values):
    if type(values) is not tuple or not all(isinstance(v, CapacityDemand) for v in values):
        raise ValueError("invalid capacity entries")
    result = {v.resource: v.amount for v in values}
    if len(result) != len(values):
        raise ValueError("duplicate capacity resource")
    return result


def _seconds(value):
    if type(value) not in (int, float) or value <= 0 or not isfinite(value):
        raise ValueError("invalid lease interval")
    return value


@dataclass(frozen=True, slots=True)
class Lease:
    correlation: Correlation
    token: str = field(repr=False)


@dataclass(slots=True)
class _Reservation:
    lease: Lease
    exclusive: frozenset[str]
    demands: dict[str, int]
    expires: float
    deadline: float
    revoked: bool = False
    started: bool = False
    effect_admitted: bool = False


class ReservationBook:
    """One scheduler's transient leases, not a store of task/result status.

    Trusted Core/domain adapters resolve exclusive physical/account identities,
    quantities and available capacity before calling this book. Proposal resource
    strings are not trusted device identities. Capacity is a caller-supplied live
    admission budget before pending reservations; unknown demand is not admitted.
    No lock is held while executing, waiting for, or cancelling a Worker.
    """

    def __init__(self, *, clock=monotonic):
        self._clock = clock
        self._lock = Lock()
        self._active: dict[str, _Reservation] = {}

    def try_reserve(self, correlation: Correlation, *, exclusive: tuple[str, ...] = (),
                    demands: tuple[CapacityDemand, ...] = (),
                    capacity: tuple[CapacityDemand, ...] = (),
                    ttl_s: float, deadline_s: float) -> Lease | None:
        if (not isinstance(correlation, Correlation) or correlation.goal is None
                or correlation.step_id is None or correlation.attempt_id is None):
            raise ValueError("planned attempt correlation required")
        return self._reserve(correlation, exclusive, demands, capacity, ttl_s, deadline_s)

    def reserve_desktop(self, trace, duration):
        if (not isinstance(trace, Correlation) or trace.goal is not None
                or trace.attempt_id is None or trace.request_id is None):
            raise ValueError("a short desktop attempt requires request correlation")
        return self._reserve(trace, _DESKTOP_RESOURCE, (), (), duration, duration)

    def reserve_model(self, correlation, *, endpoint, demands, capacity, duration):
        if (not isinstance(correlation, Correlation) or correlation.goal is not None
                or correlation.attempt_id is None or correlation.request_id is None):
            raise ValueError("a local model attempt requires request correlation")
        return self._reserve(correlation, (endpoint,), demands, capacity, duration, duration)

    def _reserve(self, correlation, exclusive, demands, capacity, ttl_s, deadline_s):
        if type(exclusive) is not tuple:
            raise ValueError("invalid exclusive resources")
        for key in exclusive:
            require_text(key, "exclusive resource")
        keys = frozenset(exclusive)
        if len(keys) != len(exclusive):
            raise ValueError("duplicate exclusive resource")
        need, budget = _quantities(demands), _quantities(capacity)
        ttl, duration = _seconds(ttl_s), _seconds(deadline_s)
        with self._lock:
            # Even an expired/revoked attempt can still be executing physically.
            # It continues to occupy resources until the actual worker exits.
            for entry in self._active.values():
                old = entry.lease.correlation
                if (old.attempt_id == correlation.attempt_id
                        or correlation.goal is not None and old.goal == correlation.goal
                        and old.step_id == correlation.step_id):
                    return None
                if keys & entry.exclusive:
                    return None
            if not self._capacity_fits(need, budget):
                return None
            now = self._clock()
            lease = Lease(correlation, uuid4().hex)
            deadline = now + duration
            self._active[lease.token] = _Reservation(
                lease, keys, need, min(now + ttl, deadline), deadline)
            return lease

    def _capacity_fits(self, need, budget) -> bool:
        used = {}
        for entry in self._active.values():
            for key, amount in entry.demands.items():
                used[key] = used.get(key, 0) + amount
        return all(used.get(key, 0) + amount <= budget.get(key, 0) for key, amount in need.items())

    def _lookup(self, lease: Lease) -> _Reservation | None:
        if not isinstance(lease, Lease):
            return None
        entry = self._active.get(lease.token)
        return entry if entry is not None and entry.lease == lease else None

    @staticmethod
    def _live(entry, now):
        return entry is not None and not entry.revoked and now < entry.expires

    def contains(self, lease: Lease) -> bool:
        with self._lock:
            return self._lookup(lease) is not None

    def valid(self, lease: Lease) -> bool:
        """Lease validity only; Core must also verify current goal/attempt."""
        with self._lock:
            return self._live(self._lookup(lease), self._clock())

    def start_once(self, lease: Lease) -> bool:
        """Consume the live attempt at the actual Worker boundary."""
        with self._lock:
            entry = self._lookup(lease)
            if not self._live(entry, self._clock()) or entry.started:
                return False
            entry.started = True
            return True

    def started(self, lease: Lease) -> bool:
        with self._lock:
            entry = self._lookup(lease)
            return entry is not None and entry.started

    def has_exclusive(self, lease: Lease) -> bool:
        with self._lock:
            entry = self._lookup(lease)
            return entry is not None and bool(entry.exclusive)

    def effect_once(self, lease: Lease) -> bool:
        with self._lock:
            entry = self._lookup(lease)
            if (not self._live(entry, self._clock()) or not entry.started
                    or not entry.exclusive or entry.effect_admitted):
                return False
            entry.effect_admitted = True
            return True

    def effect_started(self, lease: Lease) -> bool:
        with self._lock:
            entry = self._lookup(lease)
            return entry is not None and entry.effect_admitted

    def heartbeat(self, lease: Lease, *, ttl_s: float) -> bool:
        ttl = _seconds(ttl_s)
        with self._lock:
            entry = self._lookup(lease)
            now = self._clock()
            if not self._live(entry, now):
                return False
            entry.expires = min(max(entry.expires, now + ttl), entry.deadline)
            return True

    def remaining(self, lease: Lease) -> float:
        """Current TTL/deadline budget, not a fresh duration at Worker start."""
        with self._lock:
            entry = self._lookup(lease)
            now = self._clock()
            return max(0.0, entry.expires - now) if self._live(entry, now) else 0.0

    def revoke(self, lease: Lease) -> bool:
        """Fence precisely this attempt without releasing its physical resources."""
        with self._lock:
            entry = self._lookup(lease)
            if entry is None:
                return False
            entry.revoked = True
            return True

    def revoke_goal(self, goal: GoalIdentity, *, plan_version: int | None = None) -> None:
        """On Core pause/cancel/revision; revocation cannot be undone by resume."""
        if not isinstance(goal, GoalIdentity) or (plan_version is not None and
                (type(plan_version) is not int or plan_version < 1)):
            raise ValueError("invalid revocation scope")
        with self._lock:
            for entry in self._active.values():
                trace = entry.lease.correlation
                if trace.goal == goal and (plan_version is None or trace.plan_version == plan_version):
                    entry.revoked = True

    def result_matches(self, lease: Lease, correlation: Correlation) -> bool:
        """Reject a late/wrong attempt; not evidence validation or result acceptance."""
        with self._lock:
            entry = self._lookup(lease)
            return (self._live(entry, self._clock()) and
                    entry.lease.correlation == correlation)

    def release_after_exit(self, lease: Lease) -> bool:
        """Only the trusted owner calls this after actual Worker termination."""
        with self._lock:
            if self._lookup(lease) is None:
                return False
            del self._active[lease.token]
            return True


@dataclass(frozen=True, slots=True)
class _PlanDriver:
    request: object
    task: asyncio.Task


class CanonicalScheduler:
    """One application-owned scheduler; read and guarded local work.

    The caller supplies Core-authorized actions and actual resource identities.
    No UI lifetime is attached to owned tasks. No new semantic router is used.
    The final desktop/voice integration must use this same instance and ensure
    worker await completion really means physical exit (including native work).
    """

    def __init__(self, core: GoalCore, *, reservations=None, resource_probe=None):
        if not isinstance(core, GoalCore):
            raise ValueError("GoalCore required")
        self.core = core
        self.reservations = ReservationBook() if reservations is None else reservations
        if not isinstance(self.reservations, ReservationBook):
            raise ValueError("invalid reservation book")
        self._tasks: set[asyncio.Task] = set()
        self._resource_probe = resource_probe
        # Each installed plan revision owns its driver, not its own scheduler.
        # The common ReservationBook still fences physical conflicts across revisions.
        self._plans: dict[tuple[GoalIdentity, int], _PlanDriver] = {}

    async def run_step(self, candidate, request, conversation_id, *,
                            origin, catalog, workers, verifiers=None, exclusive=(), demands=(),
                            capacity=None, deadline_s=_DEFAULT_STEP_DEADLINE_S, allow_local_change=False, heartbeat_ttl_s=None):
        try:
            authorization = await self._authorize(candidate, request, conversation_id,
                                                  origin=origin, catalog=catalog,
                                                  allow_local_change=allow_local_change)
        except GoalConflict:
            return None
        state = await asyncio.to_thread(self.core.read, candidate.goal.goal_id, conversation_id,
                                        request, origin=origin)
        if not candidate_current(candidate, state):
            return None
        step = next(s for s in state.current_plan.steps if s.step_id == candidate.step_id)
        deadline_s = min(_seconds(deadline_s), step.wait_limit_s)
        task, _ = await self._start_step(candidate, authorization, conversation_id,
            origin=origin, catalog=catalog, workers=workers, verifiers=verifiers, exclusive=exclusive,
            demands=demands, capacity=capacity, deadline_s=deadline_s, heartbeat_ttl_s=heartbeat_ttl_s)
        return None if task is None else await asyncio.shield(task)

    async def run_read_step(self, candidate, request, conversation_id, **kwargs):
        """Read-only callers cannot opt into local mutation."""
        if kwargs.pop('allow_local_change', False):
            raise ValueError('read-only entry cannot admit local change')
        return await self.run_step(candidate, request, conversation_id, **kwargs)

    async def _authorize(self, candidate, request, conversation_id, *, origin, catalog,
                         allow_local_change=False):
        from .core import Authorization
        if not isinstance(candidate, ReadyCandidate):
            raise GoalConflict("invalid_ready_candidate")
        trace = Correlation.from_request(request, goal=candidate.goal,
                    plan_version=candidate.plan_version, step_id=candidate.step_id,
                    attempt_id=uuid4().hex)
        verdict = await asyncio.to_thread(self.core.authorize_plan_step, trace, request,
                                          conversation_id, origin=origin, catalog=catalog,
                                          allow_local_change=allow_local_change)
        if not isinstance(verdict, Authorization):
            raise GoalConflict("step_not_authorized")
        return verdict

    async def capacity_now(self, *, model_load=False):
        if self._resource_probe is None:
            return ()
        from .device_resources import ResourceSnapshot

        async def sample():
            observation = await asyncio.to_thread(self._resource_probe.sample)
            if not isinstance(observation, ResourceSnapshot):
                raise ValueError("invalid resource snapshot")
            return observation

        observation = await sample()
        if model_load and observation.cpu_available_millicores is None:
            # The first Windows CPU counter is a baseline, not a utilization
            # value. Take one bounded delta; don't keep polling for capacity.
            await asyncio.sleep(0.1)
            observation = await sample()
        return observation.admission_budget()

    async def _start_step(self, candidate, authorization, conversation_id, *,
                               origin, catalog, workers, verifiers=None, exclusive=(), demands=(),
                               capacity=None, deadline_s=60, control_pending=lambda: False, heartbeat_ttl_s=None):
        """Return an owned task and a signal set after admission, or None for a stale/blocked candidate.

        UI cancellation cancels only its await. The owned work drains while
        the reservation remains held. The Core goal control path is responsible
        for pausing/cancelling the actual goal.
        """
        from .core import Authorization
        from .capability import EffectKind
        from .worker import GuardedLocalWorker, HeartbeatWorker
        if (not isinstance(candidate, ReadyCandidate)
                or not isinstance(authorization, Authorization)
                or authorization.capability.effect_kind not in (EffectKind.READ_ONLY, EffectKind.LOCAL_CHANGE)):
            raise GoalConflict("read_step_authorization_required")
        verifier = verifiers.get(authorization.capability.capability_id) if hasattr(verifiers, "get") else None
        if not callable(verifier):
            return None, None
        if authorization.capability.effect_kind is EffectKind.LOCAL_CHANGE and (
                not exclusive or not isinstance(workers.get(authorization.capability.capability_id), GuardedLocalWorker)):
            return None, None
        if heartbeat_ttl_s is not None:
            heartbeat_ttl_s = _seconds(heartbeat_ttl_s)
            if (authorization.capability.effect_kind is not EffectKind.READ_ONLY
                    or not isinstance(workers.get(authorization.capability.capability_id), HeartbeatWorker)):
                return None, None
        trace = authorization.correlation
        if trace is None:
            raise GoalConflict("plan_authorization_required")
        # Measure outside the event loop and reservation lock. An absent or
        # unmeasured resource cannot grant admission for a declared demand.
        if capacity is None:
            capacity = await self.capacity_now() if demands else ()
        if control_pending():
            return None, None
        lease = self.reservations.try_reserve(
            trace, exclusive=exclusive, demands=demands, capacity=capacity,
            ttl_s=deadline_s if heartbeat_ttl_s is None else heartbeat_ttl_s,
            deadline_s=deadline_s)
        if lease is None:
            return None, None
        admitted = asyncio.Event()
        task = asyncio.create_task(self._run_owned(candidate, lease, authorization,
                    conversation_id, origin, catalog, workers, verifiers, admitted, heartbeat_ttl_s))
        self._own(task)
        return task, admitted

    def _own(self, task):
        self._tasks.add(task)

        def done(finished):
            self._tasks.discard(finished)
            if not finished.cancelled():
                finished.exception()  # consume exception even if UI disconnected
        task.add_done_callback(done)

    async def run_desktop(self, request, dispatch, can_apply):
        # Share the plan reservation without turning a short call into a plan.
        book = self.reservations
        trace = Correlation.from_request(request, attempt_id=uuid4().hex)
        until = monotonic() + _DEFAULT_STEP_DEADLINE_S
        while can_apply() and (remaining := until - monotonic()) > 0:
            lease = book.reserve_desktop(trace, remaining)
            if lease is None:
                if not self._tasks:
                    return None
                done, _ = await asyncio.wait(tuple(self._tasks), timeout=remaining,
                                             return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    return None
                continue

            async def run():
                try:
                    return await dispatch(lambda: book.valid(lease) and can_apply())
                finally:
                    book.release_after_exit(lease)

            task = asyncio.create_task(run())
            self._own(task)
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                book.revoke(lease)
                raise
        return None

    async def _run_owned(self, candidate, lease, authorization, conversation_id,
                         origin, catalog, workers, verifiers, admitted, heartbeat_ttl_s):
        from .worker import execute
        book, core = self.reservations, self.core
        request = authorization.request
        worker = None
        # No cancellation of an active native worker: timeout only fences the
        # result; physical completion releases resources. Shutdown is owned by
        # the application, not individual UI awaiters.
        try:
            try:
                await asyncio.to_thread(core.claim_step, candidate, lease, book,
                    authorization, conversation_id, origin=origin, catalog=catalog)
            except GoalConflict:
                return None
            # Worker.run is async. Actual adapters must move blocking operations
            # off the event loop, and return only after their physical work exits.
            admitted.set()
            async def heartbeat():
                return await asyncio.to_thread(core.renew_attempt, authorization, conversation_id,
                    origin=origin, catalog=catalog, lease=lease, book=book, ttl_s=heartbeat_ttl_s)
            worker = asyncio.create_task(execute(authorization, workers, authorization.scope, verifiers=verifiers,
                revalidate_plan=lambda auth: asyncio.to_thread(core.revalidate_plan_authorization,
                    auth, conversation_id, origin=origin, catalog=catalog, lease=lease, book=book),
                admit_local=lambda target: core.revalidate_local_effect(authorization, conversation_id, target=target,
                    origin=origin, catalog=catalog, lease=lease, book=book),
                heartbeat=heartbeat if heartbeat_ttl_s is not None else None))
            while True:
                done, _ = await asyncio.wait((worker,), timeout=book.remaining(lease))
                if done or not book.valid(lease):
                    break
                # A real adapter heartbeat extended TTL; wait only the remaining budget.
            if not done:
                # Deadline closes acceptance now, not when a stuck driver
                # eventually returns. Physical reservation remains occupied.
                book.revoke(lease)
                try:
                    status = await asyncio.to_thread(core.abandon_step, lease, book,
                        request, conversation_id, origin=origin, catalog=catalog)
                except GoalConflict:
                    status = None
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    if not worker.cancelled() or asyncio.current_task().cancelling():
                        raise
                except Exception:
                    pass
                return status
            try:
                result = await asyncio.shield(worker)
            except asyncio.CancelledError:
                if not worker.cancelled() or asyncio.current_task().cancelling():
                    raise
                result = None
            except Exception:
                result = None
            try:
                if not book.valid(lease):
                    return await asyncio.to_thread(core.abandon_step, lease, book,
                        request, conversation_id, origin=origin, catalog=catalog)
                return await asyncio.to_thread(core.finish_step, lease, book,
                    authorization, result, conversation_id, origin=origin, catalog=catalog)
            except GoalConflict:
                # A user mutation won the race, or the deadline crossed during
                # Core admission. A late result never becomes evidence.
                try:
                    return await asyncio.to_thread(core.abandon_step, lease, book,
                        request, conversation_id, origin=origin, catalog=catalog)
                except GoalConflict:
                    return None
        finally:
            admitted.set()
            # No public task cancellation path calls this while a Worker runs.
            # Event-loop process shutdown is not safe physical-exit proof; the
            # application must drain before shutting down (11 handles restart).
            if not asyncio.current_task().cancelling():
                # An infrastructure error during timeout persistence must not
                # make a still-running native worker's resource available.
                if worker is not None and not worker.done():
                    try:
                        await asyncio.shield(worker)
                    except asyncio.CancelledError:
                        if not worker.cancelled() or asyncio.current_task().cancelling():
                            raise
                    except Exception:
                        pass
                book.release_after_exit(lease)

    async def run_ready(self, goal: GoalIdentity, request, conversation_id, *,
                        origin, catalog, workers, requirements, verifiers=None,
                        control_pending=lambda: False, allow_local_change=False,
                        heartbeat_ttl=lambda auth: None, wait_control=None,
                        expected_plan_version=None, expected_version=None, reject_terminal_start=False):
        """Drive one accepted plan through dependency-ready waves.

        requirements is a trusted adapter callback taking Authorization and
        returning (exclusive resource identities, capacity demands). No resource
        string from model output becomes a physical lease by itself. A blocked
        plan returns its honest state; an external event can submit it again.
        The caller does not own or cancel the running plan on UI disconnect.
        """
        if not isinstance(goal, GoalIdentity):
            raise ValueError("goal identity required")
        if (goal.owner_id, goal.profile_id) != (request.owner_id, request.profile_id):
            raise GoalConflict("goal_scope_mismatch")
        state = await asyncio.to_thread(self.core.read, goal.goal_id, conversation_id,
                                        request, origin=origin)
        if state.identity != goal:
            raise GoalConflict("goal_scope_mismatch")
        if expected_plan_version is not None and state.plan_version != expected_plan_version:
            raise _PlanStartRejected(state, "stale_plan_driver")
        if state.current_plan is not None and state.current_plan.request_id != request.request_id:
            raise GoalConflict("goal_scope_mismatch")
        if reject_terminal_start and state.lifecycle in TERMINAL:
            raise _PlanStartRejected(state, "terminal_plan_replay")
        if expected_version is not None and state.version != expected_version:
            raise GoalConflict("stale_plan_driver")
        if state.current_plan is None or state.lifecycle not in RUNNABLE:
            return state
        key = (goal, state.plan_version)
        existing = self._plans.get(key)
        if existing is not None:
            if existing.request != request:
                raise GoalConflict("plan_driver_already_active")
            return await asyncio.shield(existing.task)
        task = asyncio.create_task(self._drive(goal, state.plan_version, request, conversation_id,
                    origin, catalog, workers, requirements, verifiers, control_pending,
                    allow_local_change, heartbeat_ttl, wait_control))
        driver = _PlanDriver(request, task)
        self._plans[key] = driver
        def done(finished):
            if self._plans.get(key) is driver:
                del self._plans[key]
            if not finished.cancelled():
                finished.exception()
        task.add_done_callback(done)
        return await asyncio.shield(task)

    async def run_ready_reads(self, goal, request, conversation_id, **kwargs):
        if kwargs.pop('allow_local_change', False):
            raise ValueError('read-only entry cannot admit local change')
        return await self.run_ready(goal, request, conversation_id, **kwargs)

    async def _drive(self, goal, plan_version, request, conversation_id, origin, catalog,
                     workers, requirements, verifiers, control_pending, allow_local_change,
                     heartbeat_ttl, wait_control):
        active = set()
        async def read():
            return await asyncio.to_thread(self.core.read, goal.goal_id,
                                           conversation_id, request, origin=origin)
        while True:
            state = await read()
            if state.identity != goal:
                raise GoalConflict("goal_scope_mismatch")
            # A fresh snapshot is required after each successful CAS. Only the
            # short admission transaction is serialized, never the worker body.
            scanned_version = state.version
            attempted = set()
            blocked_on = set()
            control_deferred = False

            def pending_control():
                nonlocal control_deferred
                active_control = control_pending()
                control_deferred |= active_control
                return active_control

            while (state.plan_version == plan_version and state.lifecycle in RUNNABLE
                   and not pending_control()):
                candidate = next((c for c in ready_candidates(state)
                                  if c.step_id not in attempted), None)
                if candidate is None:
                    break
                attempted.add(candidate.step_id)
                try:
                    authorization = await self._authorize(candidate, request, conversation_id,
                                                          origin=origin, catalog=catalog,
                                                          allow_local_change=allow_local_change)
                except (GoalConflict, ValueError):
                    continue
                if workers.get(authorization.capability.capability_id) is None:
                    continue
                exclusive, demands = requirements(authorization)
                plan_step = next(s for s in state.current_plan.steps
                                 if s.step_id == candidate.step_id)
                task, admitted = await self._start_step(
                    candidate, authorization, conversation_id, origin=origin,
                    catalog=catalog, workers=workers, verifiers=verifiers, exclusive=exclusive,
                    demands=demands, deadline_s=plan_step.wait_limit_s,
                    control_pending=pending_control, heartbeat_ttl_s=heartbeat_ttl(authorization))
                if task is not None:
                    active.add(task)
                    await admitted.wait()
                    state = await read()
                elif not control_pending():
                    # A competing goal may own the exclusive resource. Wait
                    # for an actual exit event, not a fixed polling interval.
                    blocked_on.update(self._tasks)
            if (control_deferred and wait_control is not None
                    and state.plan_version == plan_version and state.lifecycle in RUNNABLE):
                # Remember deferral even if capture ended during an admission await.
                # Active work is never cancelled; only the next admission waits.
                await wait_control()
                continue
            waiting = active | blocked_on
            if not waiting:
                latest = await read()
                if (latest.version != scanned_version and latest.plan_version == plan_version
                        and latest.lifecycle in RUNNABLE and not control_pending()):
                    continue  # rescan only on an observed Core state change
                return latest
            finished, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            for task in finished & active:
                task.result()  # infrastructure failures in this goal remain visible
            active.difference_update(finished)
            # Continue only on an actual completion event, not polling or blind retry.

    async def drain(self):
        """Application shutdown barrier, not a UI close handler."""
        while self._tasks or self._plans:
            pending = set(self._tasks) | {driver.task for driver in self._plans.values()}
            await asyncio.gather(*(asyncio.shield(t) for t in pending),
                                 return_exceptions=True)


@dataclass(frozen=True, slots=True)
class _SessionPlan:
    key: tuple[GoalIdentity, int]
    request: Request
    conversation_id: str
    origin: RequestOrigin
    approve: Callable[[ActionProposal], bool] | None = field(repr=False)
    open_input: Callable[[], AbstractContextManager] = field(repr=False)
    on_terminal: Callable[[GoalState], None] | None = field(repr=False)
    revoked: Event = field(default_factory=Event)


class SchedulerSession:
    """Own the one async Scheduler for a synchronous text/desktop session.

    Runtime bindings are in-memory request provenance, not task state. Closing a
    UI consumer waits for the physical work to leave; only Core goal controls
    can revoke an attempt. The loop starts only when the first plan is submitted.
    """

    def __init__(self, core, *, catalog, workers, verifiers, report, resource_probe=None):
        self._scheduler = CanonicalScheduler(core, resource_probe=resource_probe)
        self._catalog, self._workers, self._verifiers = catalog, workers, verifiers
        self._report = report
        self._bindings = {}
        self._pending = {}
        self._plan_lock = RLock()
        self._loop = None
        self._thread = None
        self._capture_lock = Lock()
        self._capture_active = False
        self._closing = False

    async def run_desktop(self, request, dispatch, can_apply):
        def current():
            return not self._closing and (can_apply is None or can_apply())

        with self._plan_lock:
            if not current():
                return None
            self._start()
            owned = asyncio.run_coroutine_threadsafe(
                self._scheduler.run_desktop(request, dispatch, current), self._loop)
        return await asyncio.wrap_future(owned)

    async def pdf_ram_available(self):
        return _quantities(await self._scheduler.capacity_now()).get("ram_bytes")

    async def acquire_model_load(self, request, timeout, *, working_bytes, cpu_threads=1):
        """Admit a verified (RAM, VRAM) demand through the same resource book."""
        if (type(working_bytes) is not tuple or len(working_bytes) != 2
                or any(type(size) is not int or size < 0 for size in working_bytes)
                or working_bytes[0] == 0 or type(cpu_threads) is not int or cpu_threads <= 0):
            return None
        ram_bytes, vram_bytes = working_bytes
        with self._capture_lock:
            if self._closing or self._capture_active:
                return None
        try:
            capacity = await self._scheduler.capacity_now(model_load=True)
            if not vram_bytes:
                available = _quantities(capacity).get("cpu_millicores", 0)
                cpu_threads = min(cpu_threads, available // 1000)
                if not cpu_threads:
                    return None
            demand = (CapacityDemand("ram_bytes", ram_bytes),
                      CapacityDemand("cpu_millicores", cpu_threads * 1000))
            if vram_bytes:
                demand += (CapacityDemand("vram_bytes", vram_bytes),
                           CapacityDemand("gpu_millicores", 10))
        except (OSError, ValueError):
            return None
        with self._capture_lock:
            if self._closing or self._capture_active:
                return None
            book = self._scheduler.reservations
            trace = Correlation.from_request(request, attempt_id=uuid4().hex)
            lease = book.reserve_model(trace, endpoint="local-model",
                                       demands=demand, capacity=capacity, duration=timeout)
            return None if lease is None else ModelLoadAdmission(
                cpu_threads, lambda: book.release_after_exit(lease))

    def set_capture_active(self, active):
        """Only local capture lifecycle, never model output or provider waits."""
        with self._capture_lock:
            if (self._closing and active) or active == self._capture_active:
                return
            self._capture_active = active
            if self._loop is not None:
                change = self._capture_released.clear if active else self._capture_released.set
                self._loop.call_soon_threadsafe(change)

    def _start(self):
        if self._loop is not None:
            return
        ready = Event()

        def run():
            with asyncio.Runner() as runner:
                with self._capture_lock:
                    self._capture_released = asyncio.Event()
                    if not self._capture_active:
                        self._capture_released.set()
                    self._loop = runner.get_loop()
                ready.set()
                self._loop.run_forever()

        self._thread = Thread(target=run, name="jarvis-scheduler")
        self._thread.start()
        ready.wait()

    def _volume_step(self, state, request):
        from .capability import EffectKind
        plan = state.current_plan
        if (request.source is not RequestSource.TEXT or plan is None or plan.request_id != request.request_id
                or state.lifecycle not in RUNNABLE):
            return None
        effects = tuple(step for step in plan.steps
                        if self._catalog.hub.get(step.action.capability_id).effect_kind is not EffectKind.READ_ONLY)
        if len(effects) != 1:
            return None
        step = effects[0]
        args = step.action.arguments
        if (step.action.capability_id != "pc.set_volume" or step.inputs or len(args) != 1
                or args[0].name != "level" or type(args[0].value) is not int or not 0 <= args[0].value <= 100):
            return None
        return step

    def volume_to_confirm(self, state, request):
        step = self._volume_step(state, request)
        return None if step is None else step.action.arguments[0].value

    def submit_approved(self, state, request, conversation_id, *, origin, approved):
        """Accept the exact number returned by a trusted local desktop prompt."""
        step = self._volume_step(state, request)
        if step is None or type(approved) is not int or step.action.arguments[0].value != approved:
            return False
        return self._submit_approved_scope(
            state, request, conversation_id, origin,
            lambda action: action.capability_id == step.action.capability_id
            and step.action.matches_arguments(action.arguments))

    def submit_document(self, state, request, conversation_id, *, origin, approved_path, approved_text, document_token, on_terminal=None):
        """Approve one exact new file and a dependent open in this session only."""
        from .windows_worker import OPEN_SAVED_NOTEPAD, SAVE_NEW_TEXT
        plan = state.current_plan
        if (request.source is not RequestSource.TEXT or plan is None or plan.request_id != request.request_id
                or state.lifecycle not in RUNNABLE or len(plan.steps) != 2
                or type(approved_path) is not str or not approved_path or type(approved_text) is not str
                or not 1 <= len(approved_text) <= 512 or not approved_text.isprintable()):
            return False
        try:
            require_identifier(document_token, "local document token")
        except ValueError:
            return False
        worker = self._workers.get(SAVE_NEW_TEXT)
        if worker is not self._workers.get(OPEN_SAVED_NOTEPAD) or not callable(
                getattr(worker, "bind_document_input", None)):
            return False
        save, opening = plan.steps
        values = (Argument("path", approved_path), Argument("text", document_token))
        if (save.action != ActionProposal(SAVE_NEW_TEXT, values)
                or opening.action != ActionProposal(OPEN_SAVED_NOTEPAD, values)
                or save.dependencies or save.inputs or opening.dependencies != (save.step_id,)
                or opening.inputs != (StepInput("saved_identity", save.step_id),)):
            return False

        def approves(action):
            if action.capability_id == SAVE_NEW_TEXT:
                return save.action.matches_arguments(action.arguments)
            if action.capability_id == OPEN_SAVED_NOTEPAD and len(action.arguments) == 3:
                identity = action.arguments[-1]
                return (opening.action.matches_arguments(action.arguments[:-1])
                        and identity.name == "saved_identity" and type(identity.value) is str)
            return False

        def open_input():
            return worker.bind_document_input(request, state.identity, state.plan_version,
                                              document_token, approved_text)

        return self._submit_approved_scope(state, request, conversation_id, origin, approves, open_input, on_terminal)

    def _submit_approved_scope(self, state, request, conversation_id, origin, approve, open_input=nullcontext, on_terminal=None):
        with self._plan_lock:
            binding = self._bindings.get(state.identity)
            if self._closing or binding is not None and binding.key[1] >= state.plan_version:
                return False
            self._submit(state, request, conversation_id, origin=origin, approve=approve, open_input=open_input, on_terminal=on_terminal)
            return True

    def submit(self, state, request, conversation_id, *, origin, resumed=False):
        with self._plan_lock:
            if not self._closing:
                self._submit(state, request, conversation_id, origin=origin, resumed=resumed)

    def _submit(self, state, request, conversation_id, *, origin, approve=None, open_input=nullcontext, on_terminal=None, resumed=False):
        plan = state.current_plan
        binding = self._bindings.get(state.identity)
        if binding is not None and state.plan_version < binding.key[1]:
            return  # A stale submission cannot revoke the newer live plan.
        if plan is None or state.lifecycle not in RUNNABLE:
            if binding is not None:
                binding.revoked.set()
            if state.lifecycle is not GoalLifecycle.PAUSED:
                self._bindings.pop(state.identity, None)
            return
        key = (state.identity, state.plan_version)
        if resumed and plan.request_id != request.request_id and (binding is None or binding.key != key):
            try:
                state = self._scheduler.core.rebind_read_plan(
                    state, request, conversation_id, origin=origin, catalog=self._catalog)
            except GoalConflict as error:
                if str(error) == "resume_requires_fresh_permission":
                    self._report("Plan sürdürülmedi: değişiklik yapan adımlar için yeni onay gerekiyor.")
                else:
                    self._report("Plan sürdürülmedi: hedef veya plan artık güncel değil.")
                return
            except ValueError:
                self._report("Plan sürdürülmedi: kayıtlı planın yeteneği artık kullanılamıyor.")
                return
            plan = state.current_plan
            key = (state.identity, state.plan_version)
        # A duplicate driver must not allocate or revoke a runtime binding.
        submitted_version, previous = self._pending.get(key, (0, None))
        if state.version <= submitted_version:
            return
        if plan.request_id == request.request_id and (binding is None or binding.key != key):
            if binding is not None:
                binding.revoked.set()
            binding = _SessionPlan(key, request, conversation_id, origin, approve, open_input, on_terminal)
            self._bindings[state.identity] = binding
        if binding is None or binding.key != key:
            return
        if not any(self._workers.get(step.action.capability_id) is not None and
                   callable(self._verifiers.get(step.action.capability_id)) for step in plan.steps):
            self._report("Plan başlamadı: kayıtlı adımlar için yürütücü veya doğrulayıcı yok.")
            return
        self._start()
        future = asyncio.run_coroutine_threadsafe(
            self._drive(binding, state.version, previous), self._loop)
        self._pending[key] = (state.version, future)
        future.add_done_callback(lambda done: self._retire(binding, done))

    def _retire(self, binding, future):
        # A newer submission owns its slot, even if the old Worker has just exited.
        error = None if future.cancelled() else future.exception()
        result = None if future.cancelled() or error is not None else future.result()
        goal, plan_version = binding.key
        with self._plan_lock:
            current = self._pending.get(binding.key)
            if current is None or current[1] is not future:
                return
            self._pending.pop(binding.key)
            if (isinstance(result, GoalState) and result.identity == goal
                    and (result.plan_version != plan_version or result.lifecycle in TERMINAL)
                    and self._bindings.get(goal) is binding):
                self._bindings.pop(goal)
        if error is not None:
            self._report("Planın sonucu doğrulanamadı.")

    async def _drive(self, binding, submitted_version, previous):
        goal, plan_version = binding.key
        request, conversation_id, origin = binding.request, binding.conversation_id, binding.origin
        approve, revoked = binding.approve, binding.revoked
        if previous is not None:
            # A resume can arrive after the old driver read PAUSED but before
            # it returned. Keep that wake, without running a second driver.
            observed = await asyncio.wrap_future(previous)
            if observed is not None and (observed.plan_version != plan_version
                                         or observed.version >= submitted_version):
                return observed
        catalog = self._catalog
        allowed = approve is not None and not revoked.is_set()
        if allowed:
            original = catalog.bind_input

            def bind_input(candidate_request, action):
                if not revoked.is_set() and candidate_request == request and approve(action):
                    return Instruction(request, action)
                return original(candidate_request, action) if original is not None else None

            catalog = replace(catalog, bind_input=bind_input)

        def requirements(authorization):
            from .windows_worker import DESKTOP_RESOURCE_OPERATIONS
            capability = authorization.capability.capability_id
            if capability == "pc.set_volume":
                return ("windows:output-volume",), ()
            if capability in DESKTOP_RESOURCE_OPERATIONS:
                return _DESKTOP_RESOURCE, ()
            return (), ()

        drive = self._scheduler.run_ready if allowed else self._scheduler.run_ready_reads
        try:
            with binding.open_input() if allowed else nullcontext():
                result = await drive(
                    goal, request, conversation_id, origin=origin, catalog=catalog,
                    workers=self._workers, verifiers=self._verifiers, requirements=requirements,
                    control_pending=lambda: not self._capture_released.is_set(),
                    wait_control=self._capture_released.wait, expected_plan_version=plan_version,
                    expected_version=submitted_version if allowed else None, allow_local_change=allowed,
                    reject_terminal_start=True)
        except _PlanStartRejected as rejected:
            return rejected.state  # Retire the rejected binding without presenting a result.
        except GoalConflict:
            return  # A newer Core decision owns this goal now.
        except (OSError, ValueError):
            self._report("Planın sonucu doğrulanamadı.")
            return
        if result.plan_version == plan_version and result.lifecycle in (
                GoalLifecycle.SUCCEEDED, GoalLifecycle.PARTIAL, GoalLifecycle.FAILED, GoalLifecycle.UNKNOWN):
            if binding.on_terminal is not None and not revoked.is_set():
                binding.on_terminal(result)
            self._report(result)
        elif result.plan_version == plan_version and result.lifecycle in RUNNABLE and ready_candidates(result):
            self._report("Plan tamamlanmadı: sıradaki adım için izin, yürütücü veya kaynak sağlanamadı.")

        return result

    def close(self):
        with self._plan_lock:
            with self._capture_lock:
                self._closing = True
                loop = self._loop
            pending = tuple(self._pending.values())
            if loop is None:
                self._bindings.clear()
                return
        try:
            for _, future in pending:
                try:
                    future.result()
                except Exception:
                    pass  # The completion callback reports unexpected failures once.
            asyncio.run_coroutine_threadsafe(self._scheduler.drain(), loop).result()
        finally:
            with self._capture_lock:
                self._loop = None
                loop.call_soon_threadsafe(loop.stop)
            self._thread.join()
            with self._plan_lock:
                self._pending.clear()
                self._bindings.clear()
