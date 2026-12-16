"""Groq Free account text/JSON adapter. No automatic tier or provider change."""

import asyncio

from .provider import (
    ModelAccess, ModelCall, ModelClass, ModelReply, ModelRoute, OutputMode,
    ProviderError, ProviderProblem,
)
from .provider_http import post_json, valid_bearer
from .openai_chat import chat_payload, chat_reply
from .wire import brain_output_schema


class GroqAdapter:
    def __init__(self, *, timeout: float = 60, max_completion_tokens: int = 2048,
                 reasoning_effort: str | None = None, strict_brain_schema: bool = False):
        if type(timeout) not in (int, float) or not 0 < timeout <= 600:
            raise ValueError("invalid model timeout")
        if type(max_completion_tokens) is not int or max_completion_tokens not in (2048, 4096):
            raise ValueError("invalid experimental completion budget")
        if reasoning_effort not in (None, "low", "medium", "high"):
            raise ValueError("invalid reasoning effort")
        if type(strict_brain_schema) is not bool:
            raise ValueError("invalid strict schema option")
        self._strict_brain_schema = strict_brain_schema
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
        if self._strict_brain_schema:
            # Explicit synthetic measurement only, no silent provider downgrade.
            if (route.model_id != "openai/gpt-oss-20b" or call.task_class is not ModelClass.BRAIN
                    or call.output is not OutputMode.JSON):
                raise ProviderError(ProviderProblem.CLASS_UNSUPPORTED)
            payload["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "brain_decision", "strict": True, "schema": brain_output_schema()}}
        try:
            async with asyncio.timeout(self._timeout):
                response = await post_json(
                    "https://api.groq.com/openai/v1/chat/completions", payload,
                    timeout=self._timeout, credential=credential,
                )
        except TimeoutError:
            raise ProviderError(ProviderProblem.TIMEOUT) from None
        return chat_reply(route, call, response)
