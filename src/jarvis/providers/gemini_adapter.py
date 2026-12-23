"""Gemini Free developer API text/JSON adapter; no tools or billing upgrade."""

import asyncio

from jarvis.providers.provider import (
    MessageRole, ModelAccess, ModelCall, ModelReply, ModelRoute, ModelUsage, OutputMode,
    ProviderError, ProviderProblem, validated_reply,
)
from jarvis.providers.provider_http import post_json, valid_bearer


class GeminiAdapter:
    def __init__(self, *, timeout: float = 60):
        if type(timeout) not in (int, float) or not 0 < timeout <= 600:
            raise ValueError("invalid model timeout")
        self._timeout = timeout

    async def generate(self, route: ModelRoute, call: ModelCall,
                       *, credential: str | None) -> ModelReply:
        if (route.provider_id != "gemini" or route.model_id != "gemini-3.5-flash-lite"
                or route.access is not ModelAccess.FREE_REMOTE or not valid_bearer(credential)):
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        system = []
        contents = []
        for message in call.messages:
            if message.role is MessageRole.SYSTEM:
                if contents:
                    raise ProviderError(ProviderProblem.INVALID_RESPONSE)
                system.append({"text": message.text})
            else:
                contents.append({"role": "user" if message.role is MessageRole.USER else "model",
                                 "parts": [{"text": message.text}]})
        if not contents or contents[0]["role"] != "user":
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        config = {"maxOutputTokens": 2048, "candidateCount": 1}
        if call.output is OutputMode.JSON:
            config["responseMimeType"] = "application/json"
        payload = {"contents": contents, "generationConfig": config}
        if system:
            payload["systemInstruction"] = {"parts": system}
        try:
            async with asyncio.timeout(self._timeout):
                response = await post_json(
                    "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
                    payload, timeout=self._timeout, credential=credential,
                )
        except TimeoutError:
            raise ProviderError(ProviderProblem.TIMEOUT) from None
        candidates = response.get("candidates")
        if type(candidates) is not list or len(candidates) != 1 or type(candidates[0]) is not dict:
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        candidate = candidates[0]
        content = candidate.get("content")
        if (candidate.get("finishReason") != "STOP" or type(content) is not dict
                or content.get("role") != "model" or type(content.get("parts")) is not list):
            raise ProviderError(ProviderProblem.INVALID_RESPONSE)
        text = []
        for part in content["parts"]:
            if (type(part) is not dict or type(part.get("text")) is not str
                    or not set(part).issubset({"text", "thought", "thoughtSignature"})
                    or ("thought" in part and type(part["thought"]) is not bool)):
                raise ProviderError(ProviderProblem.INVALID_RESPONSE)
            if part.get("thought") is not True:
                text.append(part["text"])
        usage = response.get("usageMetadata")
        usage = usage if type(usage) is dict else {}
        return validated_reply(route, call, response.get("modelVersion"), "".join(text),
                               usage=ModelUsage.reported(input_tokens=usage.get("promptTokenCount"),
                                   output_tokens=usage.get("candidatesTokenCount"),
                                   total_tokens=usage.get("totalTokenCount"),
                                   reasoning_tokens=usage.get("thoughtsTokenCount")))
