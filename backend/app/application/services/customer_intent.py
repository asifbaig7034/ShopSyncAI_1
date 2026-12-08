"""Optional privacy-limited customer-intent hint from the local Ollama model.

This module never asks an LLM to compose a customer-facing answer. It passes
only fixed, non-identifying vocabulary to a loopback model; product facts,
delivery policies and owner handover remain the service's deterministic work.
"""

from __future__ import annotations

import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request

from ...core.config import get_settings
from ...infrastructure.integrations.ollama import _local_endpoint, _open_local


ALLOWED_INTENTS = frozenset({"product", "delivery", "recommendation", "unknown"})
ALLOWED_LANGUAGES = frozenset({"en", "ur", "roman_ur"})
_SAFE_WORDS = frozenset({
    # The model sees *only* these generic shopping words; unknown tokens,
    # including customer names, locations, addresses and product names, leave
    # the application before building the prompt and cannot be reconstructed.
    "what", "which", "where", "when", "how", "do", "you", "have", "can", "please",
    "tell", "me", "show", "something", "for", "my", "a", "an", "the", "is", "are",
    "this", "that", "get", "want", "need", "needs", "looking", "about", "any", "ship",
    "shipping", "delivery", "deliver", "arrive", "arrival", "courier", "send",
    "parcel", "days", "time", "option", "options", "recommend", "recommendation",
    "suggest", "suggestion", "gift", "style", "suitable", "best", "available",
    "item", "items", "product", "products", "price", "cost", "stock", "fit",
    "size", "colour", "color", "clothes", "wear", "choice", "choices",
    # Roman Urdu words used only to identify a general shopping question.
    "kia", "kya", "ap", "aap", "ke", "pass", "paas", "mujhe", "ko", "kis",
    "konsi", "konse", "kitna", "kitne", "hai", "hain", "ho", "hogi", "hoga",
    "chahiye", "batao", "batayen", "sakte", "aur", "liya", "liye", "sasta",
    "acha", "achha", "behtar", "dikhao", "qeemat", "keemat", "kimat", "daam",
    "ki", "ka", "kab", "mil", "milega",
    # Urdu, including common alternative spellings.
    "کیا", "آپ", "کے", "پاس", "مجھے", "کون", "کونسی", "کونسے", "سا", "ہے",
    "ہیں", "چاہیے", "بتائیں", "دستیاب", "قیمت", "اسٹاک", "سفارش", "تجویز",
    "ڈیلیوری", "ترسیل", "کب", "مناسب", "تحفہ", "مصنوعات", "پراڈکٹ",
})
_WORD = re.compile(r"[a-z]+|[\u0600-\u06ff]+")
_ROMAN_WORDS = frozenset({"mujhe", "kya", "kia", "ki", "ka", "kab", "hoga", "hogi", "hai", "hain", "aap", "qeemat", "keemat", "kitna", "kitne", "chahiye", "batao", "dikhao", "acha", "achha"})
_PII = re.compile(r"\d|@|https?://|www\.|[\\/]", re.I)
_ACTIONS = re.compile(
    r"\b(?:change|update|cancel|refund|return|pay|payment|address|phone|"
    r"tracking|status|exchange|delete|edit|confirm|order|آرڈر|منسوخ|واپس)\b",
    re.I,
)


def _safe_keywords(text: str) -> str | None:
    """Redact-by-allowlist rather than guessing which free text is private."""
    if (not isinstance(text, str) or not 2 <= len(text) <= 400
            or _PII.search(text) or _ACTIONS.search(text)):
        return None
    words = _WORD.findall(text.casefold())
    safe = [word for word in words if word in _SAFE_WORDS]
    if len(safe) < 2 or len(safe) > 35:
        return None
    return " ".join(safe)


def classify_intent(text: str, *, fallback: str = "unknown", settings=None) -> str:
    """Return a restricted intent label or the caller's deterministic fallback.

    Only a local Ollama provider is eligible. A timeout, unavailable model,
    unexpected response or identifying prompt always falls back immediately.
    Customer classification has an eight-second bound inside the ten-second reply target;
    it must never force the owner chat's 60-second inference timeout on chat.
    """
    fallback = fallback if fallback in ALLOWED_INTENTS else "unknown"
    settings = settings or get_settings()
    if getattr(settings, "llm_provider", None) != "ollama":
        return fallback
    endpoint = _local_endpoint(getattr(settings, "ollama_base_url", ""))
    keywords = _safe_keywords(text)
    if endpoint is None or keywords is None:
        return fallback
    schema = {
        "type": "object",
        "properties": {"intent": {"type": "string", "enum": sorted(ALLOWED_INTENTS)}},
        "required": ["intent"],
        "additionalProperties": False,
    }
    payload = {
        "model": getattr(settings, "customer_ollama_model", settings.ollama_model),
        "messages": [
            {"role": "system", "content": (
                "Classify a shop question from generic, filtered intent words. "
                "Return JSON with exactly one intent: product, delivery, "
                "recommendation, or unknown. Price/stock/items mean product; shipping/arrival "
                "mean delivery; suggest/gift mean recommendation. قیمت/مصنوعات mean product; "
                "ڈیلیوری means delivery; تحفہ/تجویز mean recommendation. Never answer or infer details."
            )},
            {"role": "user", "content": keywords},
        ],
        "format": schema,
        "stream": False,
        "keep_alive": "30m",
        "options": {"temperature": 0, "num_predict": 48, "num_ctx": 1024, "num_thread": 4},
    }
    request = Request(
        endpoint, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST", headers={"Content-Type": "application/json"},
    )
    try:
        with _open_local(request, timeout=getattr(settings, "customer_intent_timeout_seconds", 8.0)) as response:
            result = json.loads(response.read(4096))
        if not isinstance(result, dict) or result.get("done") is not True:
            return fallback
        message = result.get("message")
        body = json.loads(message.get("content")) if isinstance(message, dict) else None
        label = body.get("intent") if isinstance(body, dict) else None
        return label if isinstance(label, str) and label in ALLOWED_INTENTS else fallback
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError):
        return fallback


def classify_intent_language(text: str, *, fallback_intent: str = "unknown",
                             fallback_language: str = "en", settings=None,
                             report_status: bool = False, warmup: bool = False) -> tuple[str, str] | tuple[str, str, str]:
    """Classify both labels from a privacy-filtered prompt in one local request.

    Callers provide a deterministic language fallback. Names, phone numbers,
    addresses, order references, product facts and the raw customer message
    never reach Ollama. A missing or untrusted result cannot control a reply.
    The default result remains a two-tuple for older callers. The optional
    status distinguishes a configured model outage from intentional privacy
    skipping so the customer receives an honest explanation only when needed.
    """
    fallback = (
        fallback_intent if fallback_intent in ALLOWED_INTENTS else "unknown",
        fallback_language if fallback_language in ALLOWED_LANGUAGES else "en",
    )

    def finish(labels: tuple[str, str], status: str):
        return (*labels, status) if report_status else labels

    settings = settings or get_settings()
    if getattr(settings, "llm_provider", None) != "ollama":
        return finish(fallback, "not_configured")
    endpoint = _local_endpoint(getattr(settings, "ollama_base_url", ""))
    keywords = _safe_keywords(text)
    if keywords is None:
        return finish(fallback, "skipped_private_or_unsupported")
    if endpoint is None:
        return finish(fallback, "unavailable")
    # Ground the response language in the already-filtered script/vocabulary.
    # Constraining the decoder to this verified hint prevents a small model
    # from changing Urdu into English while it classifies shopping intent.
    language_hint = ("ur" if re.search(r"[\u0600-\u06ff]", keywords)
                     else "roman_ur" if set(keywords.split()) & _ROMAN_WORDS else "en")
    schema = {
        "type": "object",
        "properties": {
            "intent": {"type": "string", "enum": sorted(ALLOWED_INTENTS)},
            "language": {"type": "string", "enum": [language_hint]},
        },
        "required": ["intent", "language"],
        "additionalProperties": False,
    }
    payload = {
        "model": getattr(settings, "customer_ollama_model", settings.ollama_model),
        "messages": [
            {"role": "system", "content": (
                "Return compact JSON: intent and language. Intent: price/stock/products/قیمت/مصنوعات "
                "=product; shipping/arrival/delivery/ڈیلیوری=delivery; suggest/gift/recommend/تحفہ/تجویز "
                "=recommendation; otherwise unknown. Use the supplied language hint. "
                "Never answer or infer personal details."
            )},
            {"role": "user", "content": f"language={language_hint}; words={keywords}"},
        ],
        "format": schema,
        "stream": False,
        "keep_alive": "30m",
        "options": {"temperature": 0, "num_predict": 64, "num_ctx": 1024, "num_thread": 4},
    }
    request = Request(
        endpoint, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST", headers={"Content-Type": "application/json"},
    )
    try:
        with _open_local(request, timeout=180.0 if warmup else getattr(settings, "customer_intent_timeout_seconds", 8.0)) as response:
            response_json = json.loads(response.read(4096))
        if not isinstance(response_json, dict) or response_json.get("done") is not True:
            return finish(fallback, "unavailable")
        message = response_json.get("message")
        labels = json.loads(message.get("content")) if isinstance(message, dict) else None
        if (not isinstance(labels, dict) or set(labels) != {"intent", "language"}
                or labels["intent"] not in ALLOWED_INTENTS
                or labels["language"] not in ALLOWED_LANGUAGES):
            return finish(fallback, "unavailable")
        return finish((labels["intent"], labels["language"]), "classified")
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError):
        return finish(fallback, "unavailable")
