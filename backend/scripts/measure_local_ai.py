"""Small synthetic local-inference acceptance sample, with actual provider labels."""
import json
from pathlib import Path
from time import perf_counter
from backend.app.application.services.customer_intent import classify_intent_language
from backend.app.infrastructure.integrations.llm import classify_owner_request as classify_local_request
from backend.scripts.warm_ollama import warm_model

CASES = [
    ("What products are available?", "product", "en"),
    ("When will delivery arrive?", "delivery", "en"),
    ("Please recommend a gift", "recommendation", "en"),
    ("mujhe product ki qeemat batao", "product", "roman_ur"),
    ("delivery kab hoga", "delivery", "roman_ur"),
    ("mujhe acha gift suggest karein", "recommendation", "roman_ur"),
    ("کیا مصنوعات دستیاب ہیں؟", "product", "ur"),
    ("ڈیلیوری کب ہوگی؟", "delivery", "ur"),
    ("مجھے مناسب تحفہ تجویز کریں", "recommendation", "ur"),
]

if __name__ == "__main__":
    warm_model()
    results = []
    for text, expected in (("Show products and stock", {"products", "stock"}), ("Show recent orders", {"orders"}), ("Show products, stock and recent orders", {"products", "stock", "orders"})):
        started = perf_counter()
        labels, mode = classify_local_request(text)
        seconds = perf_counter() - started
        results.append({"kind": "owner", "passed": mode == "groq" and set(labels or []) == expected and seconds <= 3, "mode": mode, "seconds": round(seconds, 3), "labels": labels})
    for text, intent, language in CASES:
        started = perf_counter()
        actual_intent, actual_language, status = classify_intent_language(text, report_status=True)
        results.append({"kind": "customer", "passed": (actual_intent, actual_language, status) == (intent, language, "classified"), "seconds": round(perf_counter() - started, 3), "intent": actual_intent, "language": actual_language, "status": status})
    accuracy = sum(row["passed"] for row in results if row["kind"] == "customer") / len(CASES)
    output = {"owner_passed": all(row["passed"] for row in results if row["kind"] == "owner"), "customer_accuracy": accuracy, "sample_size": len(CASES), "results": results}
    directory = Path("data/verification")
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "local-ai.json").write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(json.dumps(output))
    raise SystemExit(0 if output["owner_passed"] and accuracy >= 0.85 else 1)
