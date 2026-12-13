"""Stage 10 preparation: readiness and process-local resource reservations.

Core's persisted GoalState is the only task truth. A candidate or reservation
does NOT authorize execution. Core must atomically claim a current step and
accept results; the eventual Worker adapter must check the fence at the effect
boundary. Expiry/revocation never proves that an underlying worker stopped.
"""

from dataclasses import dataclass, field
from math import isfinite
from threading import Lock
from time import monotonic
from uuid import uuid4

from .core_goals import GoalState, RUNNABLE
from .decision import TaskShape
from .request import require_text
from .runtime import Correlation, GoalIdentity, GoalLifecycle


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
            used = {}
            for entry in self._active.values():
                old = entry.lease.correlation
                if old.goal == correlation.goal and (
                        old.step_id == correlation.step_id or
                        old.attempt_id == correlation.attempt_id):
                    return None
                if keys & entry.exclusive:
                    return None
                for key, amount in entry.demands.items():
                    used[key] = used.get(key, 0) + amount
            if any(used.get(key, 0) + amount > budget.get(key, 0)
                   for key, amount in need.items()):
                return None
            now = self._clock()
            lease = Lease(correlation, uuid4().hex)
            deadline = now + duration
            self._active[lease.token] = _Reservation(
                lease, keys, need, min(now + ttl, deadline), deadline)
            return lease

    def _lookup(self, lease: Lease) -> _Reservation | None:
        if not isinstance(lease, Lease):
            return None
        entry = self._active.get(lease.token)
        return entry if entry is not None and entry.lease == lease else None

    @staticmethod
    def _live(entry, now):
        return entry is not None and not entry.revoked and now < entry.expires

    def valid(self, lease: Lease) -> bool:
        """Lease validity only; Core must also verify current goal/attempt."""
        with self._lock:
            return self._live(self._lookup(lease), self._clock())

    def heartbeat(self, lease: Lease, *, ttl_s: float) -> bool:
        ttl = _seconds(ttl_s)
        with self._lock:
            entry = self._lookup(lease)
            now = self._clock()
            if not self._live(entry, now):
                return False
            entry.expires = min(max(entry.expires, now + ttl), entry.deadline)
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
