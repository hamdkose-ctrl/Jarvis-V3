"""Local Ollama transport through the Windows system HTTP client.

Only a trusted local, cloud-disabled Ollama server is supported. No pull, install,
cloud redirect, shell, external destination, or implicit model selection.
"""

import asyncio

from .provider import (
    ModelAccess, ModelCall, ModelReply, ModelRoute, ModelUsage, OutputMode,
    ProviderError, ProviderProblem, validated_reply,
)
from .provider_http import local_model_inventory, post_json


class OllamaAdapter:
    def __init__(self, *, port: int = 11434, timeout: float = 90, admission=None):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("invalid loopback port")
        if type(timeout) not in (int, float) or not 0 < timeout <= 600:
            raise ValueError("invalid model timeout")
        self._port = port
        self._admission = admission
        self._base = f"http://127.0.0.1:{port}"
        self._timeout = timeout

    def with_admission(self, admission):
        if not callable(admission):
            raise ValueError("missing local model admission")
        return OllamaAdapter(port=self._port, timeout=self._timeout, admission=admission)

    async def generate(self, route: ModelRoute, call: ModelCall,
                       *, credential: str | None) -> ModelReply:
        if route.provider_id != "ollama" or route.access is not ModelAccess.LOCAL or credential is not None:
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        try:
            async with asyncio.timeout(self._timeout):
                # Check actual model metadata before sending user content.
                info = await post_json(self._base + "/api/show", {"model": route.model_id},
                                       timeout=self._timeout)
                details = info.get("details")
                if (info.get("remote_host") or info.get("remote_model")
                        or not isinstance(details, dict) or details.get("format") != "gguf"
                        or not isinstance(info.get("model_info"), dict) or not info["model_info"]):
                    raise ProviderError(ProviderProblem.UNAVAILABLE)
                if self._admission is not None:
                    inventory = await local_model_inventory(self._port, timeout=self._timeout)
                    records = inventory.get("models")
                    matches = ([row for row in records if type(row) is dict and row.get("name") == route.model_id]
                               if type(records) is list else [])
                    size = matches[0].get("size") if len(matches) == 1 else None
                    if type(size) is not int or size <= 0:
                        raise ProviderError(ProviderProblem.UNAVAILABLE)
                    if await self._admission(size) is not True:
                        raise ProviderError(ProviderProblem.LOCAL_CAPACITY)
                payload = {
                    "model": route.model_id,
                    "messages": [{"role": message.role.value, "content": message.text}
                                 for message in call.messages],
                    "stream": False,
                    # Only on-demand local use for this initial slice; ask the server
                    # to release its model after the request. No background preloading.
                    "keep_alive": 0,
                }
                if call.output is OutputMode.JSON:
                    payload["format"] = "json"
                response = await post_json(self._base + "/api/chat", payload, timeout=self._timeout)
        except TimeoutError:
            raise ProviderError(ProviderProblem.TIMEOUT) from None
        message = response.get("message")
        if (response.get("done") is not True
                or response.get("done_reason", "stop") != "stop"
                or type(message) is not dict or message.get("role") != "assistant"
                or message.get("tool_calls")):
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        return validated_reply(route, call, response.get("model"), message.get("content"),
                               usage=ModelUsage.reported(input_tokens=response.get("prompt_eval_count"),
                                   output_tokens=response.get("eval_count")))
