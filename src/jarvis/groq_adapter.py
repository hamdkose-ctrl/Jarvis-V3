"""Groq Free account text/JSON adapter. No automatic tier or provider change."""

import asyncio

from .provider import (
    ModelAccess, ModelCall, ModelReply, ModelRoute,
    ProviderError, ProviderProblem,
)
from .provider_http import post_json, valid_bearer
from .openai_chat import chat_payload, chat_reply


class GroqAdapter:
    def __init__(self, *, timeout: float = 60, max_completion_tokens: int = 2048,
                 reasoning_effort: str | None = None):
        if type(timeout) not in (int, float) or not 0 < timeout <= 600:
            raise ValueError("invalid model timeout")
        if type(max_completion_tokens) is not int or max_completion_tokens not in (2048, 4096):
            raise ValueError("invalid experimental completion budget")
        if reasoning_effort not in (None, "low", "medium", "high"):
            raise ValueError("invalid reasoning effort")
        self._timeout = timeout
        self._max_completion_tokens = max_completion_tokens
        self._reasoning_effort = reasoning_effort

    async def generate(self, route: ModelRoute, call: ModelCall,
                       *, credential: str | None) -> ModelReply:
        if (route.provider_id != "groq" or route.access is not ModelAccess.FREE_REMOTE
                or not valid_bearer(credential)):
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        payload = chat_payload(route, call, token_field="max_completion_tokens",
                               max_tokens=self._max_completion_tokens)
        if self._reasoning_effort is not None:
            payload["reasoning_effort"] = self._reasoning_effort
        try:
            async with asyncio.timeout(self._timeout):
                response = await post_json(
                    "https://api.groq.com/openai/v1/chat/completions", payload,
                    timeout=self._timeout, credential=credential,
                )
        except TimeoutError:
            raise ProviderError(ProviderProblem.TIMEOUT) from None
        return chat_reply(route, call, response)
