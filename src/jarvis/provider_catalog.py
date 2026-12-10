"""Developer-owned model catalog; registration does not imply live availability."""

from .gemini_adapter import GeminiAdapter
from .groq_adapter import GroqAdapter
from .ollama_adapter import OllamaAdapter
from .provider import ModelAccess, ModelRoute, ProviderBinding, ProviderHub


def provider_hub() -> ProviderHub:
    groq = ModelRoute("groq", "openai/gpt-oss-20b", ModelAccess.FREE_REMOTE)
    gemini = ModelRoute("gemini", "gemini-3.5-flash-lite", ModelAccess.FREE_REMOTE)
    return ProviderHub((
        ProviderBinding(ModelRoute("ollama", "qwen2.5:3b", ModelAccess.LOCAL), OllamaAdapter()),
        ProviderBinding(groq, GroqAdapter()),
        ProviderBinding(gemini, GeminiAdapter()),
    ), alternatives=((groq, gemini),))
