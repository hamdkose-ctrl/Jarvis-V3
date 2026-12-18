"""Custom API is explicit, role-bound and never retried."""
import contextlib
import io
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from unittest.mock import AsyncMock, Mock, patch

from jarvis.__main__ import main
from jarvis.custom_provider import CustomAPI, custom_args
from jarvis.paths import ProfilePaths
from jarvis.provider import (MessageRole, ModelAccess, ModelCall, ModelClass, ModelMessage,
                             OutputMode, ProviderError, ProviderProblem)
from jarvis.provider_catalog import provider_hub
from jarvis.provider_http import post_json
from jarvis.request import RequestOrigin, RequestSource

URL = "https://api.runcomputer.id/v1"
KEY = "synthetic-test-key"


class CustomProviderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.profile = ProfilePaths(Path(directory.name) / "profile")
        self.role = ModelClass.CODE
        self.config = CustomAPI(self.role, URL, "deepseek-v4-pro", KEY)
        origin = RequestOrigin(uuid4().hex, "local", self.profile.root.name, RequestSource.TEXT)
        request = origin.create(uuid4().hex, datetime.now(timezone.utc), text="sample")
        self.call = ModelCall(request, (ModelMessage(MessageRole.USER, "sample"),),
                              OutputMode.TEXT, self.role)
        self.hub = provider_hub(custom_selection=self.config)

    async def generate(self, **kwargs):
        return await self.hub.generate(self.call, profile=self.profile,
            provider_id=self.config.route.provider_id, model_id=self.config.model, **kwargs)

    def test_custom_does_not_change_default_or_class(self):
        self.assertIs(self.config.route.access, ModelAccess.CUSTOM_REMOTE)
        self.assertEqual(self.hub.route_for(ModelClass.BRAIN).provider_id, "gemini")
        self.assertEqual(self.hub.route_for(self.role).provider_id, "groq")
        with self.assertRaises(ProviderError):
            self.hub.route_for(ModelClass.TEACHER, provider_id=self.config.route.provider_id,
                               model_id=self.config.model)
        self.assertNotIn(KEY, repr(self.config))

    def test_rejects_unsafe_or_non_chat_endpoint(self):
        for endpoint in ("http://public.example/v1", "https://127.0.0.1/v1",
                         "https://public.example/v1?x=1", "https://public.example/v1#p",
                         "https://user@public.example/v1", "https://public.example:8080/v1"):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                CustomAPI(self.role, endpoint, self.config.model, KEY)
        self.assertEqual(CustomAPI(self.role, URL + "/chat/completions", self.config.model,
                                   KEY).endpoint.url, URL + "/chat/completions")

    async def test_runcomputer_matches_address_model_and_role(self):
        response = {"model": self.config.model, "choices": [
            {"finish_reason": "stop", "message": {"role": "assistant", "content": "sample answer"}}]}
        with patch("jarvis.provider.ProfileSecrets") as vault, patch(
                "jarvis.custom_provider.post_json", AsyncMock(return_value=response)) as post:
            vault.return_value.read.return_value = self.config.encode()
            result = await self.generate()
        self.assertEqual(result.text, "sample answer")
        post.assert_awaited_once()
        endpoint, payload = post.await_args.args
        self.assertEqual(endpoint.url, URL + "/chat/completions")
        self.assertEqual(payload["model"], self.config.model)
        self.assertEqual(post.await_args.kwargs["credential"], KEY)

    async def test_paid_temporary_error_never_retries_or_falls_back(self):
        with patch("jarvis.provider.ProfileSecrets") as vault, patch(
                "jarvis.custom_provider.post_json",
                AsyncMock(side_effect=ProviderError(ProviderProblem.TRANSIENT))) as post:
            vault.return_value.read.return_value = self.config.encode()
            with self.assertRaises(ProviderError):
                await self.generate()
            with self.assertRaises(ProviderError):
                await self.generate(allow_alternative=True)
        post.assert_awaited_once()

    @unittest.skipUnless(sys.platform == "win32", "Windows curl invocation")
    async def test_transport_keeps_key_out_of_argv_and_does_not_follow_redirect(self):
        proc = Mock(returncode=0)
        proc.communicate = AsyncMock(return_value=(
            b"HTTP/1.1 302 Found\r\nLocation: https://other.example/\r\n\r\n{}\n302", None))
        with patch("jarvis.provider_http.asyncio.create_subprocess_exec",
                   AsyncMock(return_value=proc)) as launch:
            with self.assertRaises(ProviderError):
                await post_json(self.config.endpoint, {"model": self.config.model}, timeout=1, credential=KEY)
        launch.assert_awaited_once()
        argv = launch.await_args.args
        self.assertEqual(argv[-1], URL + "/chat/completions")
        self.assertNotIn("--location", argv)
        self.assertNotIn(KEY, " ".join(argv))
        self.assertIn(("Authorization: Bearer " + KEY).encode(), proc.communicate.await_args.args[0])

    async def test_replaced_credential_cannot_leak_to_previous_endpoint(self):
        changed = CustomAPI(self.role, "https://other.example/v1", self.config.model, "another-key")
        with patch("jarvis.provider.ProfileSecrets") as vault, patch(
                "jarvis.custom_provider.post_json", AsyncMock()) as post:
            vault.return_value.read.return_value = changed.encode()
            with self.assertRaises(ProviderError):
                await self.generate()
        post.assert_not_awaited()


@unittest.skipUnless(sys.platform == "win32", "Windows DPAPI")
class CustomCLITests(unittest.TestCase):
    def test_local_enrollment_and_removal_and_no_paid_brain_repair(self):
        with tempfile.TemporaryDirectory() as d:
            profile = ProfilePaths(Path(d) / "profile")
            def invoke(argv):
                with patch("sys.argv", ["jarvis", *argv]), patch(
                        "jarvis.__main__.development_profile", return_value=profile):
                    return main()

            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr), patch(
                    "jarvis.custom_provider.getpass", return_value=KEY), patch(
                    "jarvis.custom_provider.post_json", AsyncMock()) as post:
                self.assertEqual(invoke(["--configure-custom-api", "brain", "--api-base", URL,
                                         "--model", "deepseek-v4-pro"]), 0)
                self.assertEqual(invoke(["--list-custom-apis"]), 0)
                post.assert_not_awaited()
                blobs = list((profile.root / "secrets").glob("*.dpapi"))
                self.assertEqual(len(blobs), 1)
                self.assertNotIn(KEY.encode(), blobs[0].read_bytes())
                post.return_value = {"model": "deepseek-v4-pro", "choices": [{"finish_reason": "stop",
                    "message": {"role": "assistant", "content": "{}"}}]}
                with patch("sys.stdin", io.StringIO("Bana bir fikir ver.\n")):
                    self.assertEqual(invoke(["--use-custom-api", "brain"]), 1)
                post.assert_awaited_once()
                self.assertEqual(invoke(["--remove-custom-api", "brain"]), 0)
                self.assertFalse(blobs[0].exists())
                self.assertNotIn(KEY, stdout.getvalue() + stderr.getvalue())
                self.assertFalse((profile.root / "data").exists())

    def test_custom_rejects_other_routes_and_private_resume(self):
        with contextlib.redirect_stderr(io.StringIO()):
            for flag in ("--local-only", "--allow-free-alternative", "--allow-remote-recall"):
                with self.subTest(flag=flag), self.assertRaises(SystemExit):
                    custom_args(["--use-custom-api", "code", flag])
            with self.assertRaises(SystemExit):
                custom_args(["--use-custom-api", "brain", "--resume-conversation", "some-id"])
