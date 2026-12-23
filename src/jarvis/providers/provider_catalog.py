"""Developer-owned model catalog; registration does not imply live availability."""

from jarvis.providers.cloudflare_adapter import CloudflareAdapter
from jarvis.providers.gemini_adapter import GeminiAdapter
from jarvis.providers.groq_adapter import GroqAdapter
from jarvis.providers.llama_cpp_adapter import LlamaCppAdapter
from jarvis.providers.provider import ModelAccess, ModelClass, ModelRoute, ProviderBinding, ProviderHub


def provider_hub(*, local_selection=None, custom_selection=None) -> ProviderHub:
    groq_20 = ModelRoute("groq", "openai/gpt-oss-20b", ModelAccess.FREE_REMOTE)
    groq_120 = ModelRoute("groq", "openai/gpt-oss-120b", ModelAccess.FREE_REMOTE)
    groq = GroqAdapter()
    gemini = ModelRoute("gemini", "gemini-3.5-flash-lite", ModelAccess.FREE_REMOTE)
    cloudflare = ModelRoute("cloudflare", "@cf/openai/gpt-oss-20b", ModelAccess.FREE_REMOTE)
    # Initial text/JSON candidates, not a claim of domain quality. No image or embedding adapter yet.
    general = (ModelClass.RESEARCH, ModelClass.TEACHER)
    technical = (ModelClass.MATH, ModelClass.CODE)
    text_classes = (ModelClass.BRAIN, *general, *technical)
    local = () if local_selection is None else (
        ProviderBinding(ModelRoute("llama.cpp", local_selection.model.model_id, ModelAccess.LOCAL),
                        LlamaCppAdapter(local_selection), (ModelClass.BRAIN, ModelClass.RESEARCH)),)
    custom = () if custom_selection is None else (
        ProviderBinding(custom_selection.route, custom_selection, (custom_selection.role,)),)
    return ProviderHub((*local, *custom,
        # Primary language understanding, not a grant of action permission.
        ProviderBinding(gemini, GeminiAdapter(), text_classes, preferred_for=(ModelClass.BRAIN,)),
        ProviderBinding(cloudflare, CloudflareAdapter(), text_classes),
        ProviderBinding(groq_20, groq, text_classes, preferred_for=general),
        ProviderBinding(groq_120, groq, text_classes, preferred_for=technical),
    ), alternatives=((gemini, cloudflare), (groq_20, cloudflare), (groq_120, cloudflare)))
