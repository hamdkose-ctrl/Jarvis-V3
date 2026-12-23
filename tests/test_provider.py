"""Adapter contract and real Windows protected credential storage."""

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from jarvis.credentials import CredentialError, ProfileSecrets
from jarvis.paths import ProfilePaths
from jarvis.providers.provider import (
    MessageRole, ModelAccess, ModelCall, ModelClass, ModelMessage, ModelReply, ModelRoute, ModelUsage, OutputMode,
    ProviderBinding, ProviderError, ProviderHub, ProviderProblem,
)
from jarvis.request import RequestOrigin, RequestSource


class RecordingAdapter:
    """Test-only consumer; never a production provider."""

    def __init__(self):
        self.calls = []
        self.failure = False

    async def generate(self, route, call, *, credential):
        self.calls.append((route, call, credential))
        if self.failure:
            raise RuntimeError("private adapter exception")
        return ModelReply(route.model_id, "test response")


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.profile = ProfilePaths(root / "profile-a")
        self.other = ProfilePaths(root / "profile-b")
        origin = RequestOrigin(uuid4().hex, "local", self.profile.root.name, RequestSource.TEXT)
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text="private prompt")
        self.call = ModelCall(request, (ModelMessage(MessageRole.USER, request.text),))
        self.adapter = RecordingAdapter()
        self.route = ModelRoute("test-provider", "test-model", ModelAccess.FREE_REMOTE)
        self.hub = ProviderHub((ProviderBinding(self.route, self.adapter),))

    async def test_sensitive_messages_never_reach_remote_adapters(self):
        ProfileSecrets(self.profile).write(self.route.provider_id, "synthetic")
        for role in MessageRole:
            call = replace(self.call, messages=(ModelMessage(role, "token=synthetic"),))
            with self.assertRaises(ProviderError) as blocked:
                await self.hub.generate(call, profile=self.profile,
                                        provider_id=self.route.provider_id, model_id=self.route.model_id)
            self.assertEqual(blocked.exception.problem.value, "sensitive_input")
        self.assertEqual(self.adapter.calls, [])

    async def test_health_reports_observations_and_active_cooldown_without_probing(self):
        from jarvis.runtime import EventStatus
        local = replace(self.route, access=ModelAccess.LOCAL)
        sibling = replace(local, model_id="sibling")
        hub = ProviderHub((ProviderBinding(local, self.adapter, (ModelClass.BRAIN,)),
                           ProviderBinding(sibling, self.adapter)))
        initial, other_model = hub.health(self.profile)
        self.assertEqual(initial.task_classes, (ModelClass.BRAIN,))
        self.assertIsNone(initial.last_event)
        self.assertIsNone(other_model.last_event)
        self.assertEqual(self.adapter.calls, [])
        events = []
        await hub.generate(self.call, profile=self.profile, provider_id=local.provider_id,
                           model_id=local.model_id, on_event=events.append)
        self.assertIs(hub.health(self.profile)[0].last_event, events[-1])
        self.assertIs(events[-1].status, EventStatus.OK)
        self.assertIsNone(hub.health(self.other)[0].last_event)
        with patch.object(self.adapter, "generate", new_callable=AsyncMock) as generate, \
                patch("jarvis.providers.provider.monotonic", return_value=100.0):
            generate.side_effect = ProviderError(ProviderProblem.RATE_LIMITED, retry_after=60)
            with self.assertRaises(ProviderError):
                await hub.generate(self.call, profile=self.profile, provider_id=local.provider_id,
                                   model_id=local.model_id)
            first, second = hub.health(self.profile)
            self.assertIs(first.last_event.status, EventStatus.ERROR)
            self.assertEqual(first.last_event.problem.code, ProviderProblem.RATE_LIMITED.value)
            self.assertIsNone(second.last_event)
            for item in (first, second):
                self.assertIs(item.cooldown_problem, ProviderProblem.RATE_LIMITED)
                self.assertEqual(item.retry_after_s, 60)
            self.assertIsNone(hub.health(self.other)[0].cooldown_problem)
            generate.assert_awaited_once()
        with patch("jarvis.providers.provider.monotonic", return_value=161.0):
            first, second = hub.health(self.profile)
            self.assertIsNone(first.retry_after_s)
            self.assertIsNone(second.cooldown_problem)
            self.assertIs(first.last_event.status, EventStatus.ERROR)
        # Actual credential preflight is also visible without a network call.
        with self.assertRaises(ProviderError):
            await self.hub.generate(self.call, profile=self.profile,
                                    provider_id=self.route.provider_id, model_id=self.route.model_id)
        self.assertEqual(self.hub.health(self.profile)[0].last_event.problem.code,
                         ProviderProblem.CREDENTIAL_MISSING.value)
        self.assertEqual(len(self.adapter.calls), 1)

    async def test_one_catalog_and_local_route_needs_no_secret(self):
        self.assertEqual(ProviderHub().routes(), ())
        with self.assertRaises(ValueError):
            ProviderHub(self.hub.bindings + self.hub.bindings)
        with self.assertRaises(ValueError):
            ModelRoute("test", "paid", "paid")
        local = replace(self.route, access=ModelAccess.LOCAL)
        hub = ProviderHub((ProviderBinding(local, self.adapter),))
        reply = await hub.generate(self.call, profile=self.profile,
                                   provider_id=local.provider_id, model_id=local.model_id)
        self.assertEqual(reply.model_id, local.model_id)
        self.assertIs(self.adapter.calls[0][1].request, self.call.request)
        self.assertIsNone(self.adapter.calls[0][2])
        self.assertFalse(self.profile.root.exists())
        self.assertNotIn("private prompt", repr(self.call))
        with self.assertRaises(ProviderError) as error:
            await hub.generate(self.call, profile=self.profile,
                               provider_id="unknown", model_id=local.model_id)
        self.assertIs(error.exception.problem, ProviderProblem.UNAVAILABLE)
        self.assertEqual(len(self.adapter.calls), 1)

    async def test_windows_protected_credentials_and_profile_isolation(self):
        a = ProfileSecrets(self.profile)
        b = ProfileSecrets(self.other)
        self.assertIsNone(a.read(self.route.provider_id))
        self.assertFalse(self.profile.root.exists())
        a.write(self.route.provider_id, "synthetic-secret-a")
        b.write(self.route.provider_id, "synthetic-secret-b")
        self.assertEqual(a.read(self.route.provider_id), "synthetic-secret-a")
        self.assertEqual(b.read(self.route.provider_id), "synthetic-secret-b")
        self.assertIsNone(a.read("different-provider"))
        source, = (self.profile.root / "secrets").glob("*.dpapi")
        target, = (self.other.root / "secrets").glob("*.dpapi")
        self.assertNotIn(b"synthetic-secret-a", source.read_bytes())
        self.assertNotIn("synthetic-secret-a".encode("utf-16-le"), source.read_bytes())
        await self.hub.generate(self.call, profile=self.profile,
                                provider_id=self.route.provider_id, model_id=self.route.model_id)
        self.assertEqual(self.adapter.calls[0][2], "synthetic-secret-a")
        with self.assertRaises(ProviderError) as error:
            await self.hub.generate(self.call, profile=self.other,
                                    provider_id=self.route.provider_id, model_id=self.route.model_id)
        self.assertIs(error.exception.problem, ProviderProblem.PROFILE_MISMATCH)
        shutil.copyfile(source, target)
        with self.assertRaises(CredentialError):
            b.read(self.route.provider_id)
        a.write(self.route.provider_id, "replacement-secret")
        self.assertEqual(a.read(self.route.provider_id), "replacement-secret")
        self.assertEqual(len(self.adapter.calls), 1)

    async def test_missing_secret_and_adapter_failure_do_not_fallback(self):
        with self.assertRaises(ProviderError) as error:
            await self.hub.generate(self.call, profile=self.profile,
                                    provider_id=self.route.provider_id, model_id=self.route.model_id)
        self.assertIs(error.exception.problem, ProviderProblem.CREDENTIAL_MISSING)
        self.assertEqual(self.adapter.calls, [])
        ProfileSecrets(self.profile).write(self.route.provider_id, "test-secret")
        self.adapter.failure = True
        with self.assertRaises(ProviderError) as error:
            await self.hub.generate(self.call, profile=self.profile,
                                    provider_id=self.route.provider_id, model_id=self.route.model_id)
        self.assertIs(error.exception.problem, ProviderProblem.ADAPTER_FAILED)
        self.assertNotIn("private", str(error.exception))
        self.assertEqual(len(self.adapter.calls), 1)

    async def test_bounded_retry_and_permanent_errors(self):
        local = replace(self.route, access=ModelAccess.LOCAL)
        binding = ProviderBinding(local, self.adapter)
        for problem in (ProviderProblem.TRANSIENT, ProviderProblem.TIMEOUT):
            hub = ProviderHub((binding,))
            clock = [100.0]

            async def advance(delay):
                clock[0] += delay

            reply = ModelReply(local.model_id, "ok")
            with patch.object(self.adapter, "generate", new_callable=AsyncMock) as generate, \
                    patch("jarvis.providers.provider.monotonic", side_effect=lambda: clock[0]), \
                    patch("jarvis.providers.provider.sleep", side_effect=advance) as wait:
                generate.side_effect = [ProviderError(problem), reply]
                self.assertEqual(await hub.generate(self.call, profile=self.profile,
                    provider_id=local.provider_id, model_id=local.model_id),
                    replace(reply, provider_id=local.provider_id))
                self.assertEqual(generate.await_count, 2)
                wait.assert_awaited_once_with(1)
                self.assertIs(generate.await_args_list[0].args[1],
                              generate.await_args_list[1].args[1])
                generate.reset_mock()
                wait.reset_mock()
                generate.side_effect = ProviderError(problem)
                with self.assertRaises(ProviderError) as error:
                    await hub.generate(self.call, profile=self.profile,
                        provider_id=local.provider_id, model_id=local.model_id)
                self.assertIs(error.exception.problem, problem)
                self.assertEqual(generate.await_count, 2)
                wait.assert_awaited_once()
        for problem in (ProviderProblem.AUTH_REJECTED, ProviderProblem.INVALID_RESPONSE,
                        ProviderProblem.UNAVAILABLE, ProviderProblem.ADAPTER_FAILED):
            hub = ProviderHub((binding,))
            with patch.object(self.adapter, "generate", new_callable=AsyncMock) as generate, \
                    patch("jarvis.providers.provider.sleep", new_callable=AsyncMock) as wait:
                generate.side_effect = ProviderError(problem)
                with self.assertRaises(ProviderError) as error:
                    await hub.generate(self.call, profile=self.profile,
                        provider_id=local.provider_id, model_id=local.model_id)
                self.assertIs(error.exception.problem, problem)
                generate.assert_awaited_once()
                wait.assert_not_awaited()

    async def test_cooldown_scoped_to_profile_and_provider(self):
        local = replace(self.route, access=ModelAccess.LOCAL)
        second = replace(local, model_id="other-model")
        third = replace(local, provider_id="other-provider")
        hub = ProviderHub(tuple(ProviderBinding(route, self.adapter)
                                for route in (local, second, third)))
        other_origin = RequestOrigin(uuid4().hex, "local", self.other.root.name, RequestSource.TEXT)
        other_call = replace(self.call, request=other_origin.create(
            uuid4().hex, datetime.now(timezone.utc), text="other"))
        clock = [100.0]
        with patch.object(self.adapter, "generate", new_callable=AsyncMock) as generate, \
                patch("jarvis.providers.provider.monotonic", side_effect=lambda: clock[0]), \
                patch("jarvis.providers.provider.sleep", new_callable=AsyncMock) as wait:
            generate.side_effect = ProviderError(ProviderProblem.RATE_LIMITED, retry_after=120)
            with self.assertRaises(ProviderError) as error:
                await hub.generate(self.call, profile=self.profile,
                    provider_id=local.provider_id, model_id=local.model_id)
            self.assertEqual(error.exception.retry_after, 120)
            clock[0] += 20
            with self.assertRaises(ProviderError) as error:
                await hub.generate(self.call, profile=self.profile,
                    provider_id=second.provider_id, model_id=second.model_id)
            self.assertEqual(error.exception.retry_after, 100)
            generate.assert_awaited_once()
            wait.assert_not_awaited()
            generate.side_effect = None
            generate.return_value = ModelReply(local.model_id, "ok")
            await hub.generate(other_call, profile=self.other,
                provider_id=local.provider_id, model_id=local.model_id)
            await hub.generate(self.call, profile=self.profile,
                provider_id=third.provider_id, model_id=third.model_id)
            clock[0] += 100
            await hub.generate(self.call, profile=self.profile,
                provider_id=local.provider_id, model_id=local.model_id)
            self.assertEqual(generate.await_count, 4)

    async def test_cancel_during_retry_does_not_restart(self):
        local = replace(self.route, access=ModelAccess.LOCAL)
        hub = ProviderHub((ProviderBinding(local, self.adapter),))
        entered = asyncio.Event()

        async def pause(delay):
            entered.set()
            await asyncio.Event().wait()

        with patch.object(self.adapter, "generate", new_callable=AsyncMock) as generate, \
                patch("jarvis.providers.provider.sleep", side_effect=pause):
            generate.side_effect = ProviderError(ProviderProblem.TRANSIENT)
            task = asyncio.create_task(hub.generate(self.call, profile=self.profile,
                provider_id=local.provider_id, model_id=local.model_id))
            await asyncio.wait_for(entered.wait(), timeout=2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            generate.assert_awaited_once()

    async def test_explicit_free_alternative_uses_own_key_and_actual_identity(self):
        alternate = ModelRoute("alternate", "alternate-model", ModelAccess.FREE_REMOTE)
        other_adapter = RecordingAdapter()
        hub = ProviderHub((ProviderBinding(self.route, self.adapter),
                           ProviderBinding(alternate, other_adapter)),
                          alternatives=((self.route, alternate),))
        secrets = ProfileSecrets(self.profile)
        secrets.write(self.route.provider_id, "primary-key")
        secrets.write(alternate.provider_id, "alternate-key")
        with patch.object(self.adapter, "generate", new_callable=AsyncMock) as primary:
            primary.side_effect = ProviderError(ProviderProblem.RATE_LIMITED, retry_after=120)
            kwargs = dict(profile=self.profile, provider_id=self.route.provider_id,
                          model_id=self.route.model_id)
            with self.assertRaises(ProviderError):
                await hub.generate(self.call, **kwargs)
            self.assertEqual(other_adapter.calls, [])
            reply = await hub.generate(self.call, **kwargs, allow_alternative=True)
            self.assertEqual(reply.provider_id, alternate.provider_id)
            self.assertEqual(reply.model_id, alternate.model_id)
            self.assertEqual(other_adapter.calls[0][2], "alternate-key")
            self.assertIs(other_adapter.calls[0][1], self.call)
            primary.assert_awaited_once()
            self.assertEqual(primary.await_args.kwargs["credential"], "primary-key")

    async def test_alternative_rejects_unapproved_routes_credentials_and_cancellation(self):
        alternate = ModelRoute("alternate", "alternate-model", ModelAccess.FREE_REMOTE)
        other_adapter = RecordingAdapter()
        bindings = (ProviderBinding(self.route, self.adapter), ProviderBinding(alternate, other_adapter))
        for pair in ((self.route, replace(alternate, access=ModelAccess.LOCAL)),
                     (self.route, self.route), (self.route, replace(alternate, model_id="unknown"))):
            with self.assertRaises(ValueError):
                ProviderHub(bindings, alternatives=(pair,))
        secrets = ProfileSecrets(self.profile)
        secrets.write(self.route.provider_id, "primary-key")
        kwargs = dict(profile=self.profile, provider_id=self.route.provider_id,
                      model_id=self.route.model_id, allow_alternative=True)
        with self.assertRaises(ProviderError):
            await ProviderHub(bindings).generate(self.call, **kwargs)
        for problem in (ProviderProblem.AUTH_REJECTED, ProviderProblem.INVALID_RESPONSE,
                        ProviderProblem.UNAVAILABLE, ProviderProblem.RATE_LIMITED):
            hub = ProviderHub(bindings, alternatives=((self.route, alternate),))
            with patch.object(self.adapter, "generate", new_callable=AsyncMock) as primary:
                primary.side_effect = (ProviderError(problem, retry_after=120)
                    if problem is ProviderProblem.RATE_LIMITED else ProviderError(problem))
                with self.assertRaises(ProviderError) as error:
                    await hub.generate(self.call, **kwargs)
                self.assertIs(error.exception.problem, problem)
                primary.assert_awaited_once()
                self.assertEqual(other_adapter.calls, [])
        secrets.write(alternate.provider_id, "alternate-key")
        hub = ProviderHub(bindings, alternatives=((self.route, alternate),))
        with patch.object(self.adapter, "generate", new_callable=AsyncMock) as primary:
            primary.side_effect = asyncio.CancelledError()
            with self.assertRaises(asyncio.CancelledError):
                await hub.generate(self.call, **kwargs)
            self.assertEqual(other_adapter.calls, [])

    async def test_typed_class_selection_and_unsupported_modalities(self):
        from jarvis.providers.provider_catalog import provider_hub
        from jarvis.providers.llama_cpp_adapter import LocalModel, LocalSelection
        model = self.profile.root.parent / "installed.gguf"
        model.write_bytes(b"GGUF-fixture")
        hub = provider_hub(local_selection=LocalSelection(
            LocalModel("installed-fixture", model, model.stat().st_size), False))
        brain = hub.route_for(ModelClass.BRAIN)
        self.assertEqual((brain.provider_id, brain.model_id), ("gemini", "gemini-3.5-flash-lite"))
        local = hub.route_for(ModelClass.BRAIN, provider_id="llama.cpp", model_id="installed-fixture")
        self.assertIs(local.access, ModelAccess.LOCAL)
        self.assertEqual(hub.route_for(ModelClass.BRAIN, local_only=True), local)
        for task_class in (ModelClass.CODE, ModelClass.VISION):
            with self.assertRaises(ProviderError):
                hub.route_for(task_class, local_only=True)
        with self.assertRaises(ProviderError):
            hub.route_for(ModelClass.BRAIN, provider_id=brain.provider_id,
                          model_id=brain.model_id, local_only=True)
        self.assertEqual(hub.alternatives_for(local, ModelClass.BRAIN), ())
        self.assertNotIn(local, hub.alternatives_for(brain, ModelClass.BRAIN))
        self.assertEqual(tuple(item.provider_id for item in hub.alternatives_for(brain, ModelClass.BRAIN)),
                         ("cloudflare",))
        for task_class in (ModelClass.RESEARCH, ModelClass.TEACHER,
                           ModelClass.MATH, ModelClass.CODE):
            route = hub.route_for(task_class)
            self.assertEqual(route.provider_id, "groq")
            expected = "120b" if task_class in (ModelClass.MATH, ModelClass.CODE) else "20b"
            self.assertEqual(route.model_id, "openai/gpt-oss-" + expected)
            for size in ("20b", "120b"):
                model = "openai/gpt-oss-" + size
                self.assertEqual(hub.route_for(task_class, provider_id="groq",
                                               model_id=model).model_id, model)
            self.assertEqual(tuple(item.provider_id for item in hub.alternatives_for(route, task_class)),
                             ("cloudflare",))
            self.assertEqual(hub.route_for(task_class, provider_id="gemini",
                model_id="gemini-3.5-flash-lite").provider_id, "gemini")
        for task_class in (ModelClass.VISION, ModelClass.EMBEDDING):
            with self.assertRaises(ProviderError) as error:
                await hub.generate(replace(self.call, task_class=task_class), profile=self.profile)
            self.assertIs(error.exception.problem, ProviderProblem.CLASS_UNSUPPORTED)
        with self.assertRaises(ValueError):
            replace(self.call, task_class="brain")
        with self.assertRaises(ValueError):
            replace(self.call, task_class=ModelClass.BRAIN)
        with self.assertRaises(ProviderError):
            hub.route_for(ModelClass.CODE, provider_id="llama.cpp", model_id="installed-fixture")
        with self.assertRaises(ProviderError):
            hub.route_for(ModelClass.CODE, provider_id="groq")

    async def test_catalog_gemini_fallback_and_local_failure_do_not_cross_privacy_boundary(self):
        from jarvis.providers.provider_catalog import provider_hub
        from jarvis.providers.llama_cpp_adapter import LocalModel, LocalSelection
        model = self.profile.root.parent / "installed.gguf"
        model.write_bytes(b"GGUF-fixture")
        hub = provider_hub(local_selection=LocalSelection(
            LocalModel("installed-fixture", model, model.stat().st_size), False))
        primary = hub.route_for(ModelClass.BRAIN)
        local = hub.route_for(ModelClass.BRAIN, local_only=True)
        backup, = hub.alternatives_for(primary, ModelClass.BRAIN)
        call = replace(self.call, task_class=ModelClass.BRAIN, output=OutputMode.JSON)
        adapters = {b.route: AsyncMock() for b in hub.bindings}
        hub = replace(hub, bindings=tuple(replace(b, adapter=adapters[b.route])
                                          for b in hub.bindings))
        adapters[primary].generate.side_effect = ProviderError(ProviderProblem.RATE_LIMITED, retry_after=60)
        adapters[backup].generate.return_value = ModelReply(backup.model_id, "{}")
        adapters[local].generate.side_effect = ProviderError(ProviderProblem.UNAVAILABLE)
        with patch.object(ProfileSecrets, "read", return_value="fixture-key") as read:
            result = await hub.generate(call, profile=self.profile, allow_alternative=True)
            self.assertEqual(result.provider_id, "cloudflare")
            self.assertEqual([item.args[0] for item in read.call_args_list], ["gemini", "cloudflare"])
            read.reset_mock()
            for allow in (False, True):
                with self.assertRaises(ProviderError):
                    await hub.generate(call, profile=self.profile, provider_id=local.provider_id,
                                       model_id=local.model_id, allow_alternative=allow)
            read.assert_not_called()
        self.assertEqual(adapters[local].generate.await_count, 1)
        self.assertEqual(adapters[primary].generate.await_count, 1)
        self.assertEqual(adapters[backup].generate.await_count, 1)
        for route, adapter in adapters.items():
            if route not in (primary, backup, local):
                adapter.generate.assert_not_awaited()

    async def test_typed_class_uses_single_hub_and_limits_alternative(self):
        alternate = ModelRoute("alternate", "alternate-model", ModelAccess.FREE_REMOTE)
        other_adapter = RecordingAdapter()
        primary = ProviderBinding(self.route, self.adapter, (ModelClass.BRAIN,),
                                  preferred_for=(ModelClass.BRAIN,))
        secondary = ProviderBinding(alternate, other_adapter, (ModelClass.CODE,))
        hub = ProviderHub((primary, secondary), alternatives=((self.route, alternate),))
        ProfileSecrets(self.profile).write(self.route.provider_id, "primary-key")
        ProfileSecrets(self.profile).write(alternate.provider_id, "alternate-key")
        call = replace(self.call, output=OutputMode.JSON, task_class=ModelClass.BRAIN)
        with patch.object(self.adapter, "generate", new_callable=AsyncMock) as generate:
            generate.return_value = ModelReply(self.route.model_id, '{"ok":true}')
            reply = await hub.generate(call, profile=self.profile)
            self.assertEqual(reply.provider_id, self.route.provider_id)
            self.assertIs(generate.await_args.args[1], call)
            with self.assertRaises(ProviderError):
                await hub.generate(call, profile=self.profile, allow_alternative=True)
            generate.assert_awaited_once()
        self.assertEqual(other_adapter.calls, [])
        with self.assertRaises(ValueError):
            ProviderHub((primary, replace(secondary, task_classes=(ModelClass.BRAIN,),
                                          preferred_for=(ModelClass.BRAIN,))))

    async def test_brain_preference_does_not_reorder_other_classes(self):
        other = ModelRoute("alternate", "other", ModelAccess.FREE_REMOTE)
        tasks = (ModelClass.BRAIN, ModelClass.CODE)
        brain = ProviderBinding(self.route, self.adapter, tasks, preferred_for=(ModelClass.BRAIN,))
        code = ProviderBinding(other, RecordingAdapter(), tasks, preferred_for=(ModelClass.CODE,))
        hub = ProviderHub((code, brain))
        self.assertEqual(hub.route_for(ModelClass.BRAIN), self.route)
        self.assertEqual(hub.route_for(ModelClass.CODE), other)
        self.assertEqual(hub.route_for(ModelClass.BRAIN, provider_id=other.provider_id,
                                       model_id=other.model_id), other)
        with self.assertRaises(ValueError):
            replace(brain, preferred_for=(ModelClass.RESEARCH,))
        with self.assertRaises(ValueError):
            replace(brain, preferred_for=("brain",))

    async def test_three_free_routes_are_ordered_bounded_and_profile_scoped(self):
        second = ModelRoute("second", "second-model", ModelAccess.FREE_REMOTE)
        third = ModelRoute("third", "third-model", ModelAccess.FREE_REMOTE)
        adapter2, adapter3 = RecordingAdapter(), RecordingAdapter()
        bindings = (ProviderBinding(self.route, self.adapter),
                    ProviderBinding(second, adapter2), ProviderBinding(third, adapter3))
        pairs = ((self.route, second), (self.route, third))
        secrets = ProfileSecrets(self.profile)
        secrets.write(self.route.provider_id, "primary-key")
        secrets.write(third.provider_id, "third-key")
        ProfileSecrets(self.other).write(second.provider_id, "wrong-profile-key")
        kwargs = dict(profile=self.profile, provider_id=self.route.provider_id,
                      model_id=self.route.model_id, allow_alternative=True)
        for pairs_bad in (pairs + (pairs[0],), pairs + ((self.route, self.route),)):
            with self.assertRaises(ValueError):
                ProviderHub(bindings, alternatives=pairs_bad)
        # Missing second profile key: do not use another profile or stop a valid third route.
        with patch.object(self.adapter, "generate", new_callable=AsyncMock) as primary:
            primary.side_effect = ProviderError(ProviderProblem.RATE_LIMITED, retry_after=120)
            reply = await ProviderHub(bindings, alternatives=pairs).generate(self.call, **kwargs)
            self.assertEqual(reply.provider_id, third.provider_id)
            self.assertEqual(adapter2.calls, [])
            self.assertEqual(adapter3.calls[0][2], "third-key")
            primary.assert_awaited_once()
        secrets.write(second.provider_id, "second-key")
        adapter3.calls.clear()
        for problem in (ProviderProblem.RATE_LIMITED, ProviderProblem.AUTH_REJECTED,
                        ProviderProblem.INVALID_RESPONSE):
            hub = ProviderHub(bindings, alternatives=pairs)
            with patch.object(self.adapter, "generate", new_callable=AsyncMock) as primary, \
                 patch.object(adapter2, "generate", new_callable=AsyncMock) as middle:
                primary.side_effect = ProviderError(ProviderProblem.RATE_LIMITED, retry_after=120)
                middle.side_effect = (ProviderError(problem, retry_after=120)
                    if problem is ProviderProblem.RATE_LIMITED else ProviderError(problem))
                if problem is ProviderProblem.RATE_LIMITED:
                    reply = await hub.generate(self.call, **kwargs)
                    self.assertEqual(reply.provider_id, third.provider_id)
                    self.assertEqual(len(adapter3.calls), 1)
                else:
                    with self.assertRaises(ProviderError) as error:
                        await hub.generate(self.call, **kwargs)
                    self.assertIs(error.exception.problem, problem)
                    self.assertEqual(adapter3.calls, [])
                primary.assert_awaited_once()
                middle.assert_awaited_once()
                self.assertEqual(middle.await_args.kwargs["credential"], "second-key")
                adapter3.calls.clear()
        with patch.object(self.adapter, "generate", new_callable=AsyncMock) as primary, \
             patch.object(adapter2, "generate", new_callable=AsyncMock) as middle:
            primary.side_effect = ProviderError(ProviderProblem.RATE_LIMITED, retry_after=120)
            middle.side_effect = asyncio.CancelledError()
            with self.assertRaises(asyncio.CancelledError):
                await ProviderHub(bindings, alternatives=pairs).generate(self.call, **kwargs)
            self.assertEqual(adapter3.calls, [])

    async def test_reported_usage_survives_hub_and_missing_is_unknown(self):
        local = ModelRoute("local", "local-model", ModelAccess.LOCAL)
        hub = ProviderHub((ProviderBinding(local, self.adapter),))
        usage = ModelUsage.reported(input_tokens=12, output_tokens=7, total_tokens=19,
                                    reasoning_tokens=True)
        with patch.object(self.adapter, "generate", new_callable=AsyncMock) as generate:
            generate.return_value = ModelReply(local.model_id, "ok", usage=usage)
            reply = await hub.generate(self.call, profile=self.profile,
                                       provider_id=local.provider_id, model_id=local.model_id)
            self.assertEqual(reply.usage.fields(), {"input_tokens": 12, "output_tokens": 7,
                "total_tokens": 19, "reasoning_tokens": None})
            generate.return_value = ModelReply(local.model_id, "ok")
            reply = await hub.generate(self.call, profile=self.profile,
                                       provider_id=local.provider_id, model_id=local.model_id)
            self.assertTrue(all(value is None for value in reply.usage.fields().values()))
        self.assertEqual(ModelUsage.reported(input_tokens=-1, output_tokens="12",
                         total_tokens=0).fields(), {"input_tokens": None, "output_tokens": None,
                         "total_tokens": 0, "reasoning_tokens": None})
        with self.assertRaises(ValueError):
            ModelUsage(input_tokens=True)

    def test_retry_seconds_survive_binary_rounding_not_rounding_up(self):
        # (now + 120.0) - now is not exactly 120.0 for every monotonic value;
        # a plain ceil used to report 121 seconds. The conversion must stay stable.
        from jarvis.providers.provider import remaining_seconds
        self.assertEqual(remaining_seconds(120.0), 120)
        self.assertEqual(remaining_seconds(120.0000000001), 120)
        self.assertEqual(remaining_seconds(119.9999999999), 120)
        self.assertEqual(remaining_seconds(0.2), 1)
        self.assertEqual(remaining_seconds(0), 0)
        self.assertEqual(remaining_seconds(-0.5), 0)
        with self.assertRaises(ValueError):
            remaining_seconds(float("nan"))
        with self.assertRaises(ValueError):
            remaining_seconds("120")

    async def test_attempt_diagnostics_preserve_primary_error_and_blocked_cooldown(self):
        alternate = ModelRoute("alternate", "alternate-model", ModelAccess.FREE_REMOTE)
        other_adapter = RecordingAdapter()
        hub = ProviderHub((ProviderBinding(self.route, self.adapter),
                           ProviderBinding(alternate, other_adapter)),
                          alternatives=((self.route, alternate),))
        secrets = ProfileSecrets(self.profile)
        secrets.write(self.route.provider_id, "primary-key")
        secrets.write(alternate.provider_id, "alternate-key")
        events = []
        with patch.object(self.adapter, "generate", new_callable=AsyncMock) as primary:
            primary.side_effect = ProviderError(ProviderProblem.RATE_LIMITED, retry_after=120)
            kwargs = dict(profile=self.profile, provider_id=self.route.provider_id,
                          model_id=self.route.model_id, allow_alternative=True, on_event=events.append)
            await hub.generate(self.call, **kwargs)
            await hub.generate(self.call, **kwargs)
        self.assertEqual([e.event for e in events],
                         ["model.attempt", "model.attempt", "model.blocked", "model.attempt"])
        self.assertEqual([e.status.value for e in events], ["error", "ok", "error", "ok"])
        self.assertEqual([e.model.provider_id for e in events],
                         [self.route.provider_id, alternate.provider_id,
                          self.route.provider_id, alternate.provider_id])
        self.assertEqual(events[0].model.retry_after_s, 120)
        self.assertIsNone(events[2].correlation.attempt_id)
        self.assertEqual(len({e.correlation.attempt_id for e in events if e.event == "model.attempt"}), 3)
        for event in events:
            fields = event.log_fields()
            self.assertEqual(fields["request_id"], self.call.request.request_id)
            self.assertNotIn("private prompt", repr(fields))
            self.assertNotIn("primary-key", repr(fields))
            self.assertNotIn("test response", repr(fields))
            self.assertGreaterEqual(event.duration_ms, 0)

    async def test_attempt_timeout_and_user_cancel_have_distinct_diagnostics(self):
        local = replace(self.route, access=ModelAccess.LOCAL)
        hub = ProviderHub((ProviderBinding(local, self.adapter),))
        entered = asyncio.Event()
        events = []

        async def pending(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        kwargs = dict(profile=self.profile, provider_id=local.provider_id,
                      model_id=local.model_id, on_event=events.append)
        real_timeout = asyncio.timeout
        def short_timeout(seconds):
            return real_timeout(0.05 if seconds == 100 else seconds)

        with patch.object(self.adapter, "generate", side_effect=pending), \
                patch("jarvis.providers.provider.asyncio.timeout", side_effect=short_timeout):
            with self.assertRaises(ProviderError) as error:
                await hub.generate(self.call, **kwargs)
            self.assertIs(error.exception.problem, ProviderProblem.TIMEOUT)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].status.value, "error")
        self.assertEqual(events[0].problem.code, "provider_timeout")

        entered.clear()
        events.clear()
        with patch.object(self.adapter, "generate", side_effect=pending):
            task = asyncio.create_task(hub.generate(self.call, **kwargs))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].status.value, "cancelled")
        self.assertIsNone(events[0].problem)
