"""Groq Free account text/JSON adapter. No automatic tier or provider change."""

import asyncio

from jarvis.providers.provider import (
    ModelAccess, ModelCall, ModelReply, ModelRoute,
    ProviderError, ProviderProblem,
)
from jarvis.providers.provider_http import post_json, valid_bearer
from jarvis.providers.openai_chat import chat_payload, chat_reply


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
        payload = chat_payload(route, call, token_field="max_completion_tokens")
        try:
            async with asyncio.timeout(self._timeout):
                response = await post_json(
                    "https://api.groq.com/openai/v1/chat/completions", payload,
                    timeout=self._timeout, credential=credential,
                )
        except TimeoutError:
            raise ProviderError(ProviderProblem.TIMEOUT) from None
        return chat_reply(route, call, response)
