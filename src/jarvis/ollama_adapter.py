"""Local Ollama transport through the Windows system HTTP client.

Only a trusted local, cloud-disabled Ollama server is supported. No pull, install,
cloud redirect, shell, external destination, or implicit model selection.
"""

import asyncio
import json
import os
from pathlib import Path
import subprocess

from .provider import (
    ModelAccess, ModelCall, ModelReply, ModelRoute, OutputMode,
    ProviderBinding, ProviderError, ProviderHub, ProviderProblem,
)


class OllamaAdapter:
    def __init__(self, *, port: int = 11434, timeout: float = 90):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("invalid loopback port")
        if type(timeout) not in (int, float) or not 0 < timeout <= 600:
            raise ValueError("invalid model timeout")
        self._base = f"http://127.0.0.1:{port}"
        self._timeout = timeout

    async def _post(self, path: str, payload: dict) -> dict:
        root = os.environ.get("SystemRoot")
        if not root:
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        curl = Path(root) / "System32" / "curl.exe"
        if not curl.is_absolute() or not curl.is_file():
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        # --disable must be first; no user curlrc, proxy, credentials or redirects.
        process = await asyncio.create_subprocess_exec(
            str(curl), "--disable", "--silent", "--show-error", "--fail",
            "--noproxy", "*", "--proto", "=http", "--connect-timeout", "3",
            "--max-time", str(self._timeout), "--max-filesize", "4194304",
            "--header", "Content-Type: application/json", "--data-binary", "@-",
            self._base + path,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            output, _ = await process.communicate(data)
        finally:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
        if process.returncode == 28:
            raise ProviderError(ProviderProblem.TIMEOUT)
        if process.returncode != 0:
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        try:
            response = json.loads(output)
        except (ValueError, UnicodeError):
            raise ProviderError(ProviderProblem.INVALID_RESPONSE) from None
        if type(response) is not dict:
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        return response

    async def generate(self, route: ModelRoute, call: ModelCall,
                       *, credential: str | None) -> ModelReply:
        if route.provider_id != "ollama" or route.access is not ModelAccess.LOCAL or credential is not None:
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        try:
            async with asyncio.timeout(self._timeout):
                # Check actual model metadata before sending user content.
                info = await self._post("/api/show", {"model": route.model_id})
                details = info.get("details")
                if (info.get("remote_host") or info.get("remote_model")
                        or not isinstance(details, dict) or details.get("format") != "gguf"
                        or not isinstance(info.get("model_info"), dict) or not info["model_info"]):
                    raise ProviderError(ProviderProblem.UNAVAILABLE)
                payload = {
                    "model": route.model_id,
                    "messages": [{"role": message.role.value, "content": message.text}
                                 for message in call.messages],
                    "stream": False,
                }
                if call.output is OutputMode.JSON:
                    payload["format"] = "json"
                response = await self._post("/api/chat", payload)
        except TimeoutError:
            raise ProviderError(ProviderProblem.TIMEOUT) from None
        message = response.get("message")
        if (response.get("model") != route.model_id or response.get("done") is not True
                or response.get("done_reason", "stop") != "stop"
                or type(message) is not dict or message.get("role") != "assistant"
                or message.get("tool_calls") or type(message.get("content")) is not str
                or not message["content"].strip()):
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        text = message["content"]
        if call.output is OutputMode.JSON:
            try:
                if type(json.loads(text)) is not dict:
                    raise ValueError("expected JSON object")
            except (ValueError, RecursionError):
                raise ProviderError(ProviderProblem.INVALID_RESPONSE) from None
        return ModelReply(response["model"], text)


def local_provider_hub() -> ProviderHub:
    """Initial developer-controlled candidate, not a live readiness claim."""
    return ProviderHub((ProviderBinding(
        ModelRoute("ollama", "qwen2.5:3b", ModelAccess.LOCAL), OllamaAdapter()),))
