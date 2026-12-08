"""Time one fictional, structured local routing request; no business data."""
import json
from time import perf_counter
from urllib.request import Request
from backend.app.core.config import get_settings
from backend.app.infrastructure.integrations.ollama import _open_local, _local_endpoint

if __name__ == "__main__":
    settings = get_settings()
    schema = {"type": "object", "properties": {"intents": {"type": "array", "items": {"type": "string", "enum": ["products", "stock", "orders", "shipping", "risk", "unsupported"]}}}, "required": ["intents"], "additionalProperties": False}
    payload = {"model": settings.ollama_model, "messages": [
        {"role": "system", "content": "Classify shop request topics. Return only JSON with intents: products, stock, orders, shipping, risk, unsupported. Include every requested topic. Use unsupported for unrelated requests. Do not answer or take actions."},
        {"role": "user", "content": "Show products, stock and recent orders"}],
        "format": schema, "stream": False, "keep_alive": "30m",
        "options": {"temperature": 0, "num_predict": 48, "num_ctx": 512, "num_thread": 4}}
    started = perf_counter()
    with _open_local(Request(_local_endpoint(settings.ollama_base_url), data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}), timeout=60) as response:
        result = json.load(response)
    print(json.dumps({"seconds": round(perf_counter() - started, 3), "classification": result.get("message", {}).get("content"), **{field: result.get(field) for field in ("load_duration", "prompt_eval_count", "prompt_eval_duration", "eval_count", "eval_duration")}}))
