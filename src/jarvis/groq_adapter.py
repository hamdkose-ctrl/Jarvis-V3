"""Groq Free account text/JSON adapter. No automatic tier or provider change."""

import asyncio

from .provider import (
    ModelAccess, ModelCall, ModelReply, ModelRoute, OutputMode,
    ProviderError, ProviderProblem, validated_reply,
)
from .provider_http import post_json, valid_bearer


class GroqAdapter:
    def __init__(self, *, timeout: float = 60):
        if type(timeout) not in (int, float) or not 0 < timeout <= 600:
            raise ValueError("invalid model timeout")
        self._timeout = timeout

    async def generate(self, route: ModelRoute, call: ModelCall,
                       *, credential: str | None) -> ModelReply:
        if (route.provider_id != "groq" or route.access is not ModelAccess.FREE_REMOTE
                or not valid_bearer(credential)):
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        messages = [{"role": message.role.value, "content": message.text}
                    for message in call.messages]
        payload = {
            "model": route.model_id,
            "messages": messages,
            "stream": False,
            "max_completion_tokens": 2048,
        }
        if call.output is OutputMode.JSON:
            payload["response_format"] = {"type": "json_object"}
            messages.insert(0, {"role": "system", "content": "Return only a valid JSON object."})
        try:
            async with asyncio.timeout(self._timeout):
                response = await post_json(
                    "https://api.groq.com/openai/v1/chat/completions", payload,
                    timeout=self._timeout, credential=credential,
                )
        except TimeoutError:
            raise ProviderError(ProviderProblem.TIMEOUT) from None
        choices = response.get("choices")
        if type(choices) is not list or len(choices) != 1 or type(choices[0]) is not dict:
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        choice = choices[0]
        message = choice.get("message")
        if (choice.get("finish_reason") != "stop" or type(message) is not dict
                or message.get("role") != "assistant" or message.get("tool_calls")
                or message.get("refusal")):
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        return validated_reply(route, call, response.get("model"), message.get("content"))
