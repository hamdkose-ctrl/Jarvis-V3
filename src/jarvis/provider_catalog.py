"""Developer-owned model catalog; registration does not imply live availability."""

from .cloudflare_adapter import CloudflareAdapter
from .gemini_adapter import GeminiAdapter
from .groq_adapter import GroqAdapter
from .ollama_adapter import OllamaAdapter
from .provider import ModelAccess, ModelClass, ModelRoute, ProviderBinding, ProviderHub


def provider_hub() -> ProviderHub:
    groq = ModelRoute("groq", "openai/gpt-oss-20b", ModelAccess.FREE_REMOTE)
    gemini = ModelRoute("gemini", "gemini-3.5-flash-lite", ModelAccess.FREE_REMOTE)
    cloudflare = ModelRoute("cloudflare", "@cf/openai/gpt-oss-20b", ModelAccess.FREE_REMOTE)
    # Initial text/JSON candidates, not a claim of domain quality. No image or embedding adapter yet.
    text_classes = (ModelClass.BRAIN, ModelClass.RESEARCH, ModelClass.TEACHER, ModelClass.MATH, ModelClass.CODE)
    return ProviderHub((
        ProviderBinding(ModelRoute("ollama", "qwen2.5:3b", ModelAccess.LOCAL), OllamaAdapter()),
        ProviderBinding(groq, GroqAdapter(), text_classes, preferred=True),
        ProviderBinding(gemini, GeminiAdapter(), text_classes),
        ProviderBinding(cloudflare, CloudflareAdapter(), text_classes),
    ), alternatives=((groq, cloudflare), (groq, gemini)))
