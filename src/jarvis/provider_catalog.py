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
    specialist_classes = (ModelClass.RESEARCH, ModelClass.TEACHER, ModelClass.MATH, ModelClass.CODE)
    text_classes = (ModelClass.BRAIN, *specialist_classes)
    return ProviderHub((
        ProviderBinding(ModelRoute("ollama", "qwen2.5:3b", ModelAccess.LOCAL), OllamaAdapter()),
        ProviderBinding(gemini, GeminiAdapter(), text_classes, preferred_for=(ModelClass.BRAIN,)),
        ProviderBinding(cloudflare, CloudflareAdapter(), text_classes),
        ProviderBinding(groq, GroqAdapter(), text_classes, preferred_for=specialist_classes),
    ), alternatives=((gemini, cloudflare), (gemini, groq),
                     (groq, cloudflare), (groq, gemini)))
