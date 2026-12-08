"""Conservative routing for owner questions and reviewed business actions.

The configured LLM normally classifies an owner request. These local rules
keep the *demo* usable without a key. Action recognition only proposes an
owner decision; it never authorizes or executes a write.
"""

from __future__ import annotations

import re

SUPPORTED_INTENTS = frozenset({"products", "stock", "shipping", "orders"})
KNOWN_LABELS = SUPPORTED_INTENTS | {"risk", "unsupported"}

_WORDS = {
    "products": ("product", "products", "catalog", "catalogue", "item", "items", "price", "prices", "پروڈکٹ", "مصنوعات"),
    "stock": ("stock", "stocks", "inventory", "quantity", "available", "availability", "low-stock", "اسٹاک", "دستیاب"),
    "shipping": ("ship", "shipped", "shipping", "shipment", "dispatch"),
    "orders": ("order", "orders", "ordar", "ordaron", "orderon", "sales", "booking",
               "bookings", "pending approval", "pending approvals", "pending orders",
               "refund", "return",
               "آرڈر", "آرڈرز"),
    "risk": ("risk", "fraud", "suspicious", "خطرہ", "فراڈ"),
    "unsupported": ("competitor", "courier", "instagram", "facebook", "marketing", "profit", "invoice", "social media", "publish", "post", "schedule",
                    "weather", "forecast", "joke", "football", "sports", "movie"),
}


def _contains(text: str, words: tuple[str, ...]) -> bool:
    return any(re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)", text) for word in words)


def detect_intents(message: str) -> list[str]:
    """Infer simple domains locally; this is labelled a demo, never an LLM."""
    text = message.casefold()
    return [name for name, words in _WORDS.items() if _contains(text, words)]


def validated_intents(labels: list[str] | None) -> list[str]:
    if not isinstance(labels, list):
        return []
    return list(dict.fromkeys(label for label in labels if isinstance(label, str) and label in KNOWN_LABELS))


def requested_actions(message: str) -> list[str]:
    """Return all action kinds so multi-action requests can be clarified."""
    text = message.casefold()
    actions: list[str] = []
    # Consider each clause independently: "refund order X and show status"
    # contains both a sensitive request and an ordinary read-only request.
    for clause in re.split(r"\s+(?:and|then|also)\s+|[,;]", text):
        if _contains(clause, ("show", "list", "view", "report", "status", "history", "check")):
            continue
        if re.search(r"\b(refund|reimburse)\b", clause):
            actions.append("refund")
        if (_contains(clause, ("ship", "dispatch")) or
                (_contains(clause, ("mark", "set", "update")) and _contains(clause, ("shipped",)))) and _contains(clause, ("order", "orders")):
            actions.append("ship")
        if _contains(clause, ("price", "prices", "قیمت")) and _contains(clause, ("change", "set", "update", "بدل")):
            actions.append("price_change")
        if _contains(clause, ("publish", "schedule", "شائع")) and _contains(text, ("post", "ad", "campaign", "instagram", "facebook", "شائع")):
            actions.append("publish_post")
    return list(dict.fromkeys(actions))


def sensitive_action(message: str) -> str | None:
    """Recognize explicit requests needing a separate owner action approval."""
    actions = requested_actions(message)
    return actions[0] if actions else None
