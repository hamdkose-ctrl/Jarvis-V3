"""Common OpenAI-compatible chat wire format, not a provider or routing policy."""

from .provider import ModelCall, ModelRoute, OutputMode, ProviderError, ProviderProblem, validated_reply


def chat_payload(route: ModelRoute, call: ModelCall, *, token_field: str) -> dict:
    messages = [{"role": message.role.value, "content": message.text} for message in call.messages]
    payload = {"model": route.model_id, "messages": messages, "stream": False, token_field: 2048}
    if call.output is OutputMode.JSON:
        payload["response_format"] = {"type": "json_object"}
        messages.insert(0, {"role": "system", "content": "Return only a valid JSON object."})
    return payload


def chat_reply(route: ModelRoute, call: ModelCall, response: dict):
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
