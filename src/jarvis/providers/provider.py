"""Single asynchronous model boundary; no intent routing or execution."""

import asyncio
from asyncio import sleep
import json
from math import ceil
from pathlib import Path
from time import monotonic, perf_counter
from datetime import datetime, timezone
from uuid import uuid4
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Callable, Protocol

from jarvis.credentials import CredentialError, ProfileSecrets
from jarvis.datapolicy import contains_secret
from jarvis.paths import ProfilePaths
from jarvis.request import Request, require_text
from jarvis.runtime import Correlation, EventStatus, ModelDiagnostic, ModelUsage, RuntimeEvent, RuntimeProblem


def remaining_seconds(wait: float) -> int:
    """Whole retry seconds from a monotonic difference.

    Subtracting monotonic timestamps is inexact in binary floating point:
    (now + 120.0) - now can be 120.0000000001, so a plain ceil reports one
    second too many. This absorbs that rounding only, never a real duration.
    """
    if type(wait) not in (int, float) or wait != wait:
        raise ValueError("invalid retry duration")
    return max(0, ceil(wait - 1e-6))


class ModelAccess(StrEnum):
    LOCAL = "local"
    FREE_REMOTE = "free_remote"
    CUSTOM_REMOTE = "custom_remote"


class MessageRole(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


class ModelClass(StrEnum):
    BRAIN = "brain"
    RESEARCH = "research"
    TEACHER = "teacher"
    MATH = "math"
    CODE = "code"
    VISION = "vision"
    EMBEDDING = "embedding"


class OutputMode(StrEnum):
    TEXT = "text"
    JSON = "json"


@dataclass(frozen=True, slots=True)
class ModelMessage:
    role: MessageRole
    text: str = field(repr=False)

    def __post_init__(self):
        if not isinstance(self.role, MessageRole):
            raise ValueError("invalid model message role")
        require_text(self.text, "model message text")


@dataclass(frozen=True, slots=True)
class ModelCall:
    request: Request = field(repr=False)
    messages: tuple[ModelMessage, ...] = field(repr=False)
    output: OutputMode = OutputMode.TEXT
    task_class: ModelClass | None = None

    def __post_init__(self):
        if not isinstance(self.request, Request):
            raise ValueError("invalid model request")
        if (type(self.messages) is not tuple or not self.messages or
                not all(isinstance(message, ModelMessage) for message in self.messages)):
            raise ValueError("invalid model messages")
        if not isinstance(self.output, OutputMode):
            raise ValueError("invalid output mode")
        if self.task_class is not None and not isinstance(self.task_class, ModelClass):
            raise ValueError("invalid model class")
        if self.task_class is ModelClass.BRAIN and self.output is not OutputMode.JSON:
            raise ValueError("Brain requires JSON output")


@dataclass(frozen=True, slots=True)
class ModelRoute:
    provider_id: str
    model_id: str
    access: ModelAccess

    def __post_init__(self):
        require_text(self.provider_id, "provider id")
        require_text(self.model_id, "model id")
        if not isinstance(self.access, ModelAccess):
            raise ValueError("invalid model access")


@dataclass(frozen=True, slots=True)
class ModelReply:
    model_id: str
    text: str = field(repr=False)
    provider_id: str | None = None
    usage: ModelUsage = field(default_factory=ModelUsage)

    def __post_init__(self):
        if self.provider_id is not None:
            require_text(self.provider_id, "reported provider id")
        require_text(self.model_id, "reported model id")
        require_text(self.text, "model reply")
        if not isinstance(self.usage, ModelUsage):
            raise ValueError("invalid model usage")


class ProviderProblem(StrEnum):
    LOCAL_CAPACITY = "local_capacity"
    SENSITIVE_INPUT = "sensitive_input"
    UNAVAILABLE = "provider_unavailable"
    PROFILE_MISMATCH = "profile_mismatch"
    CREDENTIAL_MISSING = "credential_missing"
    CREDENTIAL_STORE = "credential_store_failed"
    ADAPTER_FAILED = "adapter_failed"
    INVALID_RESPONSE = "invalid_model_response"
    TIMEOUT = "provider_timeout"
    RATE_LIMITED = "provider_rate_limited"
    TRANSIENT = "provider_transient"
    AUTH_REJECTED = "provider_auth_rejected"
    CLASS_UNSUPPORTED = "model_class_unsupported"


class ProviderError(Exception):
    def __init__(self, problem: ProviderProblem, *, retry_after: int | None = None):
        if not isinstance(problem, ProviderProblem):
            raise ValueError("invalid provider problem")
        if retry_after is not None and (problem not in (ProviderProblem.RATE_LIMITED, ProviderProblem.TRANSIENT)
                or type(retry_after) is not int or retry_after < 0):
            raise ValueError("invalid retry-after")
        self.problem = problem
        self.retry_after = retry_after
        super().__init__(problem.value)


def validated_reply(route: ModelRoute, call: ModelCall, model_id, text,
                    *, usage: ModelUsage | None = None) -> ModelReply:
    """Common output identity and format checks; domain schema belongs to Brain."""
    if model_id != route.model_id or type(text) is not str or not text.strip():
        raise ProviderError(ProviderProblem.INVALID_RESPONSE)
    if call.output is OutputMode.JSON:
        try:
            if type(json.loads(text)) is not dict:
                raise ValueError("expected JSON object")
        except (ValueError, RecursionError):
            raise ProviderError(ProviderProblem.INVALID_RESPONSE) from None
    return ModelReply(model_id, text, route.provider_id, usage if usage is not None else ModelUsage())


class ModelAdapter(Protocol):
    async def generate(self, route: ModelRoute, call: ModelCall,
                       *, credential: str | None) -> ModelReply:
        """Return model output, not a Brain decision or executed action."""
        ...


@dataclass(frozen=True, slots=True)
class ProviderBinding:
    route: ModelRoute
    adapter: ModelAdapter = field(repr=False)
    task_classes: tuple[ModelClass, ...] = ()
    preferred_for: tuple[ModelClass, ...] = ()

    def __post_init__(self):
        if not isinstance(self.route, ModelRoute) or not callable(
                getattr(self.adapter, "generate", None)):
            raise ValueError("invalid developer provider binding")
        if (type(self.task_classes) is not tuple
                or not all(isinstance(item, ModelClass) for item in self.task_classes)
                or len(set(self.task_classes)) != len(self.task_classes)
                or type(self.preferred_for) is not tuple
                or not all(isinstance(item, ModelClass) and item in self.task_classes
                           for item in self.preferred_for)
                or len(set(self.preferred_for)) != len(self.preferred_for)
                or (self.preferred_for and self.route.access is not ModelAccess.FREE_REMOTE)
                or any(item in (ModelClass.VISION, ModelClass.EMBEDDING) for item in self.task_classes)):
            raise ValueError("invalid text-model class binding")


@dataclass(frozen=True, slots=True)
class ModelHealth:
    """Read-only last observation, not a promise of current model availability."""

    route: ModelRoute
    task_classes: tuple[ModelClass, ...]
    last_event: RuntimeEvent | None = field(default=None, repr=False)
    cooldown_problem: ProviderProblem | None = None
    retry_after_s: int | None = None


@dataclass(frozen=True, slots=True)
class ProviderHub:
    """Developer-owned bindings are the only catalog, not proof of live health.

    Empty until real adapters exist and their free/local terms are verified.
    The trusted local caller supplies the actual profile, not a model-chosen path.
    """

    bindings: tuple[ProviderBinding, ...] = ()
    # Only developer-approved, live-tested text/JSON pairs, never arbitrary model output.
    alternatives: tuple[tuple[ModelRoute, ModelRoute], ...] = ()
    _cooldowns: dict[tuple[Path, str], tuple[float, ProviderProblem]] = field(
        default_factory=dict, init=False, repr=False, compare=False)

    _last_observations: dict[tuple[Path, ModelRoute], RuntimeEvent] = field(
        default_factory=dict, init=False, repr=False, compare=False)

    def __post_init__(self):
        if type(self.bindings) is not tuple or not all(
                isinstance(binding, ProviderBinding) for binding in self.bindings):
            raise ValueError("invalid provider catalog")
        identities = {(b.route.provider_id, b.route.model_id) for b in self.bindings}
        if len(identities) != len(self.bindings):
            raise ValueError("duplicate provider route")
        preferred_classes = [task_class for binding in self.bindings
                             for task_class in binding.preferred_for]
        if len(set(preferred_classes)) != len(preferred_classes):
            raise ValueError("duplicate preferred model class")
        if type(self.alternatives) is not tuple:
            raise ValueError("invalid alternative catalog")
        pairs = set()
        providers_by_primary = {}
        for pair in self.alternatives:
            if type(pair) is not tuple or len(pair) != 2:
                raise ValueError("invalid alternative pair")
            primary, alternative = pair
            if (not isinstance(primary, ModelRoute) or not isinstance(alternative, ModelRoute)
                    or primary not in self.routes() or alternative not in self.routes()
                    or primary.access is not ModelAccess.FREE_REMOTE
                    or alternative.access is not ModelAccess.FREE_REMOTE
                    or primary.provider_id == alternative.provider_id or pair in pairs):
                raise ValueError("invalid alternative route")
            providers = providers_by_primary.setdefault(primary, set())
            if alternative.provider_id in providers or len(providers) >= 2:
                raise ValueError("duplicate provider or too many alternatives")
            providers.add(alternative.provider_id)
            pairs.add(pair)

    def routes(self) -> tuple[ModelRoute, ...]:
        return tuple(binding.route for binding in self.bindings)

    def health(self, profile: ProfilePaths) -> tuple[ModelHealth, ...]:
        """One view of catalog support, observed access and existing retry state."""
        if not isinstance(profile, ProfilePaths):
            raise ValueError("trusted profile required")
        root = profile.root.resolve()
        now = monotonic()
        rows = []
        for binding in self.bindings:
            route = binding.route
            pending = self._cooldowns.get((root, route.provider_id))
            active = pending is not None and pending[0] > now
            rows.append(ModelHealth(
                route, binding.task_classes, self._last_observations.get((root, route)),
                pending[1] if active else None,
                remaining_seconds(pending[0] - now) if active else None))
        return tuple(rows)

    def route_for(self, task_class: ModelClass, *, provider_id: str | None = None,
                  model_id: str | None = None, local_only: bool = False) -> ModelRoute:
        """Select from the same catalog; never interpret request text or infer intent."""
        if (not isinstance(task_class, ModelClass) or type(local_only) is not bool
                or ((provider_id is None) != (model_id is None))):
            raise ProviderError(ProviderProblem.CLASS_UNSUPPORTED)
        local_candidates = []
        for binding in self.bindings:
            if task_class not in binding.task_classes:
                continue
            if local_only and binding.route.access is not ModelAccess.LOCAL:
                continue
            if provider_id is None:
                if local_only:
                    local_candidates.append(binding.route)
                elif task_class in binding.preferred_for:
                    return binding.route
            elif (binding.route.provider_id, binding.route.model_id) == (provider_id, model_id):
                return binding.route
        # No silent remote route or arbitrary choice between several local models.
        if len(local_candidates) == 1:
            return local_candidates[0]
        raise ProviderError(ProviderProblem.CLASS_UNSUPPORTED)

    def alternatives_for(self, route: ModelRoute, task_class: ModelClass | None = None) -> tuple[ModelRoute, ...]:
        """Ordered, developer-approved candidates from the same catalog."""
        return tuple(alternative for primary, alternative in self.alternatives
                     if primary == route and (task_class is None or any(
                         binding.route == alternative and task_class in binding.task_classes
                         for binding in self.bindings)))

    async def generate(self, call: ModelCall, *, profile: ProfilePaths,
                       provider_id: str | None = None, model_id: str | None = None,
                       allow_alternative: bool = False,
                       on_event: Callable[[RuntimeEvent], None] | None = None) -> ModelReply:
        if (not isinstance(call, ModelCall) or not isinstance(profile, ProfilePaths)
                or call.request.owner_id != "local"
                or call.request.profile_id != profile.root.name):
            raise ProviderError(ProviderProblem.PROFILE_MISMATCH)
        if call.task_class is not None:
            route = self.route_for(call.task_class, provider_id=provider_id, model_id=model_id)
            provider_id, model_id = route.provider_id, route.model_id
        binding = next((item for item in self.bindings
                        if (item.route.provider_id, item.route.model_id) ==
                           (provider_id, model_id)), None)
        if binding is None or type(allow_alternative) is not bool or (on_event is not None and not callable(on_event)):
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        alternatives = self.alternatives_for(binding.route, call.task_class) if allow_alternative else ()
        if allow_alternative and not alternatives:
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        # A flat, bounded sequence; never recurse through an alternative's policy.
        retryable = (ProviderProblem.RATE_LIMITED, ProviderProblem.TRANSIENT, ProviderProblem.TIMEOUT)
        try:
            async with asyncio.timeout(120) as overall:
                try:
                    return await self._generate_route(binding, call, profile, on_event, overall)
                except ProviderError as primary_error:
                    if not alternatives or primary_error.problem not in retryable:
                        raise
                    last_error = primary_error
                    for route in alternatives:
                        candidate = next(item for item in self.bindings if item.route == route)
                        try:
                            return await self._generate_route(candidate, call, profile, on_event, overall)
                        except ProviderError as error:
                            if error.problem in (ProviderProblem.CREDENTIAL_MISSING, ProviderProblem.CREDENTIAL_STORE):
                                continue
                            if error.problem not in retryable:
                                raise
                            last_error = error
                    raise last_error from None
        except TimeoutError:
            raise ProviderError(ProviderProblem.TIMEOUT) from None

    async def _generate_route(self, binding: ProviderBinding, call: ModelCall,
                              profile: ProfilePaths,
                              on_event: Callable[[RuntimeEvent], None] | None,
                              overall: asyncio.Timeout) -> ModelReply:
        route = binding.route
        def emit(started, *, attempt_id=None, error=None, usage=None, cancelled=False):
            event = RuntimeEvent(
                Correlation.from_request(call.request, attempt_id=attempt_id),
                "provider", "model.attempt" if attempt_id is not None else "model.blocked",
                datetime.now(timezone.utc), round((perf_counter() - started) * 1000, 3),
                EventStatus.CANCELLED if cancelled else EventStatus.ERROR if error else EventStatus.OK,
                source=call.request.source,
                problem=None if error is None else RuntimeProblem(error.problem.value),
                model=ModelDiagnostic(route.provider_id, route.model_id, usage,
                                      None if error is None else error.retry_after))
            # A blocked sensitive request or user cancellation is not a provider
            # health observation. All other outcomes use the existing event.
            if not cancelled and (error is None or error.problem is not ProviderProblem.SENSITIVE_INPUT):
                self._last_observations[(profile.root.resolve(), route)] = event
            if on_event is not None:
                on_event(event)

        credential = None
        preflight = perf_counter()
        if route.access is not ModelAccess.LOCAL:
            if any(contains_secret(message.text) for message in call.messages):
                error = ProviderError(ProviderProblem.SENSITIVE_INPUT)
                emit(preflight, error=error)
                raise error
            try:
                credential = await asyncio.to_thread(ProfileSecrets(profile).read, route.provider_id)
            except (CredentialError, OSError, ValueError):
                error = ProviderError(ProviderProblem.CREDENTIAL_STORE)
                emit(preflight, error=error)
                raise error from None
            if credential is None:
                error = ProviderError(ProviderProblem.CREDENTIAL_MISSING)
                emit(preflight, error=error)
                raise error
        # One policy at the model boundary. No adapter retry or semantic fallback.
        key = (profile.root.resolve(), route.provider_id)
        deadline = monotonic() + 100
        try:
            async with asyncio.timeout(100) as route_timeout:
                for attempt in range(1 if route.access is ModelAccess.CUSTOM_REMOTE else 2):
                    pending = self._cooldowns.get(key)
                    now = monotonic()
                    if pending is not None:
                        until, problem = pending
                        if until > now:
                            error = ProviderError(problem, retry_after=remaining_seconds(until - now))
                            emit(perf_counter(), error=error)
                            raise error
                        self._cooldowns.pop(key, None)
                    started = perf_counter()
                    attempt_id = uuid4().hex
                    try:
                        try:
                            result = await binding.adapter.generate(route, call, credential=credential)
                        except ProviderError:
                            raise
                        except Exception:
                            raise ProviderError(ProviderProblem.ADAPTER_FAILED) from None
                        if not isinstance(result, ModelReply):
                            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
                        result = validated_reply(route, call, result.model_id, result.text, usage=result.usage)
                    except asyncio.CancelledError:
                        if overall.expired() or route_timeout.expired():
                            emit(started, attempt_id=attempt_id, error=ProviderError(ProviderProblem.TIMEOUT))
                        else:
                            emit(started, attempt_id=attempt_id, cancelled=True)
                        raise
                    except ProviderError as error:
                        if error.problem in (ProviderProblem.RATE_LIMITED, ProviderProblem.TRANSIENT):
                            default = 60 if error.problem is ProviderProblem.RATE_LIMITED else 1
                            delay = max(1, error.retry_after if error.retry_after is not None else default)
                            now = monotonic()
                            until = now + delay
                            old = self._cooldowns.get(key)
                            if old is not None and old[0] > until:
                                until, problem = old
                                wait = until - now
                            else:
                                problem = error.problem
                                # The delay just granted is exact; subtracting the stored
                                # deadline back would reintroduce the rounding above.
                                wait = delay
                            self._cooldowns[key] = (until, problem)
                            blocked = ProviderError(problem, retry_after=remaining_seconds(wait))
                            emit(started, attempt_id=attempt_id, error=blocked)
                            if (route.access is ModelAccess.CUSTOM_REMOTE or attempt
                                    or wait > 2 or now + wait >= deadline):
                                raise blocked from None
                            await sleep(wait)
                            continue
                        emit(started, attempt_id=attempt_id, error=error)
                        if (route.access is not ModelAccess.CUSTOM_REMOTE
                                and error.problem is ProviderProblem.TIMEOUT and not attempt
                                and monotonic() + 1 < deadline):
                            await sleep(1)
                            continue
                        raise
                    emit(started, attempt_id=attempt_id, usage=result.usage)
                    return result
        except TimeoutError:
            raise ProviderError(ProviderProblem.TIMEOUT) from None
        raise AssertionError("bounded attempts exhausted")
