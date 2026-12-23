"""Cloudflare Workers AI Free account adapter; explicit account, no AI Gateway."""

import asyncio

from jarvis.providers.provider import ModelAccess, ModelCall, ModelReply, ModelRoute, ProviderError, ProviderProblem
from jarvis.providers.provider_http import post_json, valid_bearer, valid_cloudflare_account
from jarvis.providers.openai_chat import chat_payload, chat_reply


class CloudflareAdapter:
    def __init__(self, *, timeout: float = 60):
        if type(timeout) not in (int, float) or not 0 < timeout <= 600:
            raise ValueError("invalid model timeout")
        self._timeout = timeout

    async def generate(self, route: ModelRoute, call: ModelCall,
                       *, credential: str | None) -> ModelReply:
        if (route.provider_id != "cloudflare" or route.model_id != "@cf/openai/gpt-oss-20b"
                or route.access is not ModelAccess.FREE_REMOTE or type(credential) is not str):
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        account, sep, token = credential.partition(":")
        if not sep or not valid_cloudflare_account(account) or not valid_bearer(token):
            raise ProviderError(ProviderProblem.UNAVAILABLE)
        url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1/chat/completions"
        payload = chat_payload(route, call, token_field="max_tokens")
        try:
            async with asyncio.timeout(self._timeout):
                response = await post_json(url, payload, timeout=self._timeout, credential=token)
        except TimeoutError:
            raise ProviderError(ProviderProblem.TIMEOUT) from None
        return chat_reply(route, call, response)
