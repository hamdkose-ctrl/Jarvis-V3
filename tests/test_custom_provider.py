"""Custom API is explicit, role-bound and never retried."""
import contextlib
import io
import json
import socket
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from unittest.mock import AsyncMock, Mock, patch

from jarvis.__main__ import main
from jarvis.providers.custom_provider import CustomAPI, custom_args
from jarvis.paths import ProfilePaths
from jarvis.providers.provider import (MessageRole, ModelAccess, ModelCall, ModelClass, ModelMessage,
                             OutputMode, ProviderError, ProviderProblem)
from jarvis.providers.provider_catalog import provider_hub
from jarvis.providers.provider_http import post_json
from jarvis.request import RequestOrigin, RequestSource

URL = "https://api.example.com/v1"
KEY = "synthetic-test-key"


class CustomProviderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.profile = ProfilePaths(Path(directory.name) / "profile")
        self.role = ModelClass.CODE
        self.config = CustomAPI(self.role, URL, "example-model", KEY)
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

    async def test_private_dns_blocks_transport_before_sending_key(self):
        def row(address, family=socket.AF_INET):
            return (family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, 443))
        for rows in ([row("127.0.0.1")],
                     [row("8.8.8.8"), row("192.168.1.1")],
                     [row("64:ff9b::7f00:1", socket.AF_INET6)],
                     [row("2002:7f00:1::", socket.AF_INET6)]):
            with tempfile.TemporaryDirectory() as root:
                curl = Path(root) / "System32" / "curl.exe"
                curl.parent.mkdir()
                curl.touch()
                process = Mock(returncode=0)
                process.communicate = AsyncMock(return_value=(b"HTTP/1.1 200 OK\r\n\r\n{}\n200", None))
                with (self.subTest(rows=rows), patch.dict("os.environ", {"SystemRoot": root}),
                      patch("subprocess.CREATE_NO_WINDOW", 0, create=True),
                      patch("socket.getaddrinfo", return_value=rows),
                      patch("jarvis.providers.provider_http.asyncio.create_subprocess_exec",
                            AsyncMock(return_value=process)) as launch):
                    with self.assertRaises(ProviderError) as rejected:
                        await post_json(self.config.endpoint, {}, timeout=3, credential=KEY)
                    self.assertIs(rejected.exception.problem, ProviderProblem.UNAVAILABLE)
                    launch.assert_not_awaited()

    async def test_public_ip_is_pinned_and_free_route_is_unchanged(self):
        with tempfile.TemporaryDirectory() as root:
            curl = Path(root) / "System32" / "curl.exe"
            curl.parent.mkdir()
            curl.touch()
            process = Mock(returncode=0)
            process.communicate = AsyncMock(return_value=(b"HTTP/1.1 200 OK\r\n\r\n{}\n200", None))
            for family, ip, pin in ((socket.AF_INET, "8.8.8.8", "8.8.8.8"),
                                    (socket.AF_INET6, "2606:4700:4700::1111", "[2606:4700:4700::1111]")):
                rows = [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443))]
                with (self.subTest(ip=ip), patch.dict("os.environ", {"SystemRoot": root}),
                      patch("subprocess.CREATE_NO_WINDOW", 0, create=True),
                      patch("socket.getaddrinfo", return_value=rows) as dns,
                      patch("jarvis.providers.provider_http.asyncio.create_subprocess_exec",
                            AsyncMock(return_value=process)) as launch):
                    await post_json(self.config.endpoint, {}, timeout=3, credential=KEY)
                    self.assertIn(f"api.example.com:443:{pin}", launch.await_args.args)
                    self.assertEqual(launch.await_args.args[-1], self.config.endpoint.url)
                    dns.assert_called_once()
                    dns.reset_mock()
                    await post_json("https://api.groq.com/openai/v1/chat/completions", {},
                                    timeout=3, credential=KEY)
                    self.assertNotIn("--resolve", launch.await_args.args)
                    dns.assert_not_called()

    def test_key_is_not_allowed_in_public_settings(self):
        for base, model in ((URL, KEY), (URL + "/" + KEY, self.config.model)):
            with self.subTest(base=base, model=model), self.assertRaises(ValueError):
                CustomAPI(self.role, base, model, KEY)

    async def test_echoed_key_in_output_and_prompt_is_blocked(self):
        from dataclasses import replace
        response = {"model": self.config.model, "choices": [
            {"finish_reason": "stop", "message": {"role": "assistant", "content": KEY}}]}
        with patch("jarvis.providers.provider.ProfileSecrets") as vault, patch(
                "jarvis.providers.custom_provider.post_json", AsyncMock(return_value=response)) as post:
            vault.return_value.read.return_value = self.config.encode()
            with self.assertRaises(ProviderError):
                await self.generate()
            post.assert_awaited_once()
            post.reset_mock()
            self.call = replace(self.call, messages=(ModelMessage(MessageRole.USER, KEY),))
            with self.assertRaises(ProviderError):
                await self.generate()
            post.assert_not_awaited()

    async def test_escaped_key_in_brain_json_is_blocked(self):
        from dataclasses import replace
        config = CustomAPI(ModelClass.BRAIN, URL, "model", KEY)
        call = replace(self.call, task_class=ModelClass.BRAIN, output=OutputMode.JSON)
        response = {"model": config.model, "choices": [{"finish_reason": "stop",
                    "message": {"role": "assistant", "content": '{"reply":"\\u0073' + KEY[1:] + '"}'}}]}
        with patch("jarvis.providers.provider.ProfileSecrets") as vault, patch(
                "jarvis.providers.custom_provider.post_json", AsyncMock(return_value=response)) as post:
            vault.return_value.read.return_value = config.encode()
            with self.assertRaises(ProviderError) as rejected:
                await provider_hub(custom_selection=config).generate(call, profile=self.profile,
                    provider_id=config.route.provider_id, model_id=config.model)
            self.assertIs(rejected.exception.problem, ProviderProblem.INVALID_RESPONSE)
            post.assert_awaited_once()

    async def test_explicit_token_field_and_existing_record_compatibility(self):
        from dataclasses import replace
        legacy = json.dumps({"base": URL, "model": self.config.model, "key": KEY})
        self.assertEqual(CustomAPI.decode(self.role, legacy).token_field, "max_tokens")
        self.config = replace(self.config, token_field="max_completion_tokens")
        self.hub = provider_hub(custom_selection=self.config)
        response = {"model": self.config.model, "choices": [
            {"finish_reason": "stop", "message": {"role": "assistant", "content": "answer"}}]}
        with patch("jarvis.providers.provider.ProfileSecrets") as vault, patch(
                "jarvis.providers.custom_provider.post_json", AsyncMock(return_value=response)) as post:
            vault.return_value.read.return_value = self.config.encode()
            await self.generate()
        self.assertEqual(post.await_args.args[1]["max_completion_tokens"], 2048)
        self.assertNotIn("max_tokens", post.await_args.args[1])

    async def test_custom_matches_address_model_and_role(self):
        response = {"model": self.config.model, "choices": [
            {"finish_reason": "stop", "message": {"role": "assistant", "content": "sample answer"}}]}
        with patch("jarvis.providers.provider.ProfileSecrets") as vault, patch(
                "jarvis.providers.custom_provider.post_json", AsyncMock(return_value=response)) as post:
            vault.return_value.read.return_value = self.config.encode()
            result = await self.generate()
        self.assertEqual(result.text, "sample answer")
        post.assert_awaited_once()
        endpoint, payload = post.await_args.args
        self.assertEqual(endpoint.url, URL + "/chat/completions")
        self.assertEqual(payload["model"], self.config.model)
        self.assertEqual(post.await_args.kwargs["credential"], KEY)

    async def test_paid_temporary_error_never_retries_or_falls_back(self):
        with patch("jarvis.providers.provider.ProfileSecrets") as vault, patch(
                "jarvis.providers.custom_provider.post_json",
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
        with patch("socket.getaddrinfo", return_value=[
                (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("8.8.8.8", 443))]) as dns, patch(
                "jarvis.providers.provider_http.asyncio.create_subprocess_exec",
                AsyncMock(return_value=proc)) as launch:
            with self.assertRaises(ProviderError):
                await post_json(self.config.endpoint, {"model": self.config.model}, timeout=1, credential=KEY)
        launch.assert_awaited_once()
        argv = launch.await_args.args
        self.assertEqual(argv[-1], URL + "/chat/completions")
        self.assertNotIn("--location", argv)
        dns.assert_called_once()
        self.assertIn("--resolve", argv)
        self.assertIn("api.example.com:443:8.8.8.8", argv)
        self.assertNotIn(KEY, " ".join(argv))
        self.assertIn(("Authorization: Bearer " + KEY).encode(), proc.communicate.await_args.args[0])

    async def test_replaced_credential_cannot_leak_to_previous_endpoint(self):
        changed = CustomAPI(self.role, "https://other.example/v1", self.config.model, "another-key")
        with patch("jarvis.providers.provider.ProfileSecrets") as vault, patch(
                "jarvis.providers.custom_provider.post_json", AsyncMock()) as post:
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
                    "jarvis.providers.custom_provider.getpass", return_value=KEY), patch(
                    "jarvis.providers.custom_provider.post_json", AsyncMock()) as post:
                self.assertEqual(invoke(["--configure-custom-api", "brain", "--api-base", URL,
                                         "--model", "example-model"]), 0)
                self.assertEqual(invoke(["--list-custom-apis"]), 0)
                post.assert_not_awaited()
                blobs = list((profile.root / "secrets").glob("*.dpapi"))
                self.assertEqual(len(blobs), 1)
                self.assertNotIn(KEY.encode(), blobs[0].read_bytes())
                post.return_value = {"model": "example-model", "choices": [{"finish_reason": "stop",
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
