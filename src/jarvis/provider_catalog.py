"""Developer-owned model catalog; registration does not imply live availability."""

from .groq_adapter import GroqAdapter
from .ollama_adapter import OllamaAdapter
from .provider import ModelAccess, ModelRoute, ProviderBinding, ProviderHub


def provider_hub() -> ProviderHub:
    return ProviderHub((
        ProviderBinding(ModelRoute("ollama", "qwen2.5:3b", ModelAccess.LOCAL), OllamaAdapter()),
        ProviderBinding(ModelRoute("groq", "openai/gpt-oss-20b", ModelAccess.FREE_REMOTE), GroqAdapter()),
    ))
