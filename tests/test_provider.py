"""Adapter contract and real Windows protected credential storage."""

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import shutil
import tempfile
import unittest
from uuid import uuid4

from jarvis.credentials import CredentialError, ProfileSecrets
from jarvis.paths import ProfilePaths
from jarvis.provider import (
    MessageRole, ModelAccess, ModelCall, ModelMessage, ModelReply, ModelRoute,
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
