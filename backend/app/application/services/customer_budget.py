"""Grounded, language-aware product suggestions within a customer's stated budget.

Prices and stock are supplied by the current owner's UC-4 catalogue. This
module reads no other customer's information and never writes orders.
"""

from __future__ import annotations

from decimal import Decimal
import re
import unicodedata


_BUDGET = re.compile(
    r"\b(?:budget|under|below|within|up\s*to|upto|at\s*most|max(?:imum)?|"
    r"price\s*range|se\s*kam|ke\s*andar|tak)\b"
    r"|(?<!\w)[0-9][0-9,.]*\s*(?:mein|me)\b"
    r"|\d+\s*میں|بجٹ|سے\s*کم|کے\s*اندر|تک|زیادہ\s*سے\s*زیادہ|روپے",
    re.I,
)
_AMOUNT = re.compile(
    r"(?<![\w])(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]{1,7})(?:\.[0-9]{1,2})?(?![\w])"
)
_TERMS = re.compile(r"[^\W_]+", re.UNICODE)
_GENERIC = {
    "budget", "under", "within", "below", "price", "range", "product", "products",
    "recommend", "suggest", "show", "please", "available", "stock", "item", "items",
    "need", "want", "looking", "find", "something", "some", "what", "which",
    "buy", "purchase", "order", "kharid", "kharidna", "khareed", "khareedna", "mangwa",
    "about", "have", "could", "would", "like", "tell", "the", "for", "and",
    "from", "your", "that", "this", "only", "pkr", "rupees", "maximum",
    "mujhe", "mera", "mere", "meri", "mein", "chahiye", "dikhao", "sasta",
    "kya", "hai", "hain", "koi", "kuch", "liye", "batao", "milega", "kitna",
    "میرا", "میری", "مجھے", "چاہیے", "دکھائیں", "ہے", "ہیں", "کیا",
    "بجٹ", "مصنوعات", "تجویز", "قیمت", "میں", "مناسب", "روپے",
    "خرید", "خریدنا", "لینا",
}
_CATEGORY_ALIASES = {"بیگ": "bag", "شرٹ": "shirt", "قمیص": "shirt",
                     "جوتے": "shoe", "جوتا": "shoe", "مگ": "mug", "کپ": "cup"}

ASK_FOR_AMOUNT = {
    "en": "Tell me your budget in PKR and what kind of product you want; I'll check the available catalogue.",
    "roman_ur": "Apna budget PKR mein aur kis qisam ka product chahiye bata dein; available cheezen check karta hoon.",
    "ur": "اپنا بجٹ پاکستانی روپے میں اور مطلوبہ مصنوعات بتائیں؛ میں دستیاب اشیا چیک کروں گا۔",
}
NO_MATCH = {
    "en": "No in-stock product matches that budget right now. Please try another budget or product.",
    "roman_ur": "Is budget mein filhal koi matching product stock mein nahi hai. Dosra budget ya product bata dein.",
    "ur": "اس بجٹ میں فی الحال کوئی متعلقہ مصنوعات اسٹاک میں نہیں۔ دوسرا بجٹ یا چیز بتائیں۔",
}


def _ascii_digits(text: str) -> str:
    return "".join(str(unicodedata.decimal(char)) if char.isdecimal() else char for char in text)


def has_budget_request(text: str) -> bool:
    return bool(_BUDGET.search(text))


def budget_cents(text: str) -> int | None:
    """Only an explicit budget expression can constrain product suggestions."""
    text = _ascii_digits(text)
    cues = list(_BUDGET.finditer(text))
    if not cues:
        return None
    numbers = []
    for item in _AMOUNT.finditer(text):
        value = int(Decimal(item.group().replace(",", "")) * 100)
        if 0 < value <= 1_000_000_000:
            numbers.append((item, value))
    if not numbers:
        return None
    # If a customer gives a lower and upper price range, use the upper bound;
    # no product above it may be shown. Otherwise prefer the nearest amount to
    # the budget cue so quantities and order IDs do not become the budget.
    if len(numbers) >= 2 and re.search(r"\b(?:between|from|range)\b|سے.{0,20}تک", text, re.I):
        return max(value for _item, value in numbers[:2])
    return min(numbers, key=lambda pair: min(
        abs(pair[0].start() - cue.end()) if pair[0].start() >= cue.end()
        else abs(cue.start() - pair[0].end()) for cue in cues))[1]


def _terms(text: str) -> set[str]:
    words = {term for term in _TERMS.findall(text.casefold())
             if len(term) >= 3 and any(char.isalpha() for char in term)
             and term not in _GENERIC}
    return words | {_CATEGORY_ALIASES[term] for term in words if term in _CATEGORY_ALIASES} | {
        term[:-1] for term in words if term.isascii() and term.endswith("s") and len(term) >= 4
    }


def suggest_in_budget(text: str, language: str, products: list[dict], *,
                      limit_cents: int) -> str:
    """Use only current in-stock, active products priced inside the requested limit."""
    eligible = [product for product in products[:100]
                if product.get("active", 1) == 1
                and product.get("stock_qty", 0) > 0
                and isinstance(product.get("price_cents"), int)
                and 0 < product["price_cents"] <= limit_cents]
    requested_terms = _terms(text)
    if requested_terms:
        eligible = [product for product in eligible
                    if requested_terms.intersection(_terms(product.get("name", "")))]
    if not eligible:
        return NO_MATCH[language]
    eligible.sort(key=lambda product: (product["price_cents"], product.get("name", "")))
    prefix = {
        "en": f"In-stock options within PKR {limit_cents / 100:,.2f}: ",
        "roman_ur": f"PKR {limit_cents / 100:,.2f} tak stock mein ye options hain: ",
        "ur": f"PKR {limit_cents / 100:,.2f} تک دستیاب اشیا: ",
    }[language]
    lines = []
    for product in eligible[:5]:
        price = f"PKR {product['price_cents'] / 100:,.2f}"
        if language == "ur":
            lines.append(f"{product['name']} — قیمت: {price}۔ دستیاب اسٹاک: {product['stock_qty']}۔")
        elif language == "roman_ur":
            lines.append(f"{product['name']} — Qeemat: {price}. Stock mein: {product['stock_qty']}.")
        else:
            lines.append(f"{product['name']} — Price: {price}. Available stock: {product['stock_qty']}.")
    return prefix + "\n" + "\n".join(lines)
