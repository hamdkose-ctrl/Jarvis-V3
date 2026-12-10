"""Local Ollama transport through the Windows system HTTP client.

Only a trusted local, cloud-disabled Ollama server is supported. No pull, install,
cloud redirect, shell, external destination, or implicit model selection.
"""

import asyncio

from .provider import (
    ModelAccess, ModelCall, ModelReply, ModelRoute, ModelUsage, OutputMode,
    ProviderError, ProviderProblem, validated_reply,
)
from .provider_http import post_json


class OllamaAdapter:
    def __init__(self, *, port: int = 11434, timeout: float = 90):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("invalid loopback port")
        if type(timeout) not in (int, float) or not 0 < timeout <= 600:
            raise ValueError("invalid model timeout")
        self._base = f"http://127.0.0.1:{port}"
        self._timeout = timeout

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
