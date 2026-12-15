"""Developer-owned model catalog; registration does not imply live availability."""

from .cloudflare_adapter import CloudflareAdapter
from .gemini_adapter import GeminiAdapter
from .groq_adapter import GroqAdapter
from .llama_cpp_adapter import LlamaCppAdapter, MODEL
from .provider import ModelAccess, ModelClass, ModelRoute, ProviderBinding, ProviderHub


def provider_hub() -> ProviderHub:
    groq_20 = ModelRoute("groq", "openai/gpt-oss-20b", ModelAccess.FREE_REMOTE)
    groq_120 = ModelRoute("groq", "openai/gpt-oss-120b", ModelAccess.FREE_REMOTE)
    groq = GroqAdapter()
    gemini = ModelRoute("gemini", "gemini-3.5-flash-lite", ModelAccess.FREE_REMOTE)
    cloudflare = ModelRoute("cloudflare", "@cf/openai/gpt-oss-20b", ModelAccess.FREE_REMOTE)
    # Initial text/JSON candidates, not a claim of domain quality. No image or embedding adapter yet.
    general = (ModelClass.RESEARCH, ModelClass.TEACHER)
    technical = (ModelClass.MATH, ModelClass.CODE)
    text_classes = (ModelClass.BRAIN, *general, *technical)
    return ProviderHub((
        # Explicit local Brain candidate only; no default, remote fallback or quality claim.
        ProviderBinding(ModelRoute("llama.cpp", MODEL, ModelAccess.LOCAL),
                        LlamaCppAdapter(), (ModelClass.BRAIN,)),
        ProviderBinding(gemini, GeminiAdapter(), text_classes, preferred_for=(ModelClass.BRAIN,)),
        ProviderBinding(cloudflare, CloudflareAdapter(), text_classes),
        ProviderBinding(groq_20, groq, text_classes, preferred_for=general),
        ProviderBinding(groq_120, groq, text_classes, preferred_for=technical),
    ), alternatives=((gemini, cloudflare), (gemini, groq_20),
                     (groq_20, cloudflare), (groq_20, gemini),
                     (groq_120, cloudflare), (groq_120, gemini)))
