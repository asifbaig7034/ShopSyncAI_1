"""Time one fictional, structured local routing request; no business data."""
import json
from time import perf_counter
from backend.app.core.config import get_settings
from backend.app.infrastructure.integrations.llm import invoke_json

if __name__ == "__main__":
    settings = get_settings()
    schema = {"type": "object", "properties": {"intents": {"type": "array", "items": {"type": "string", "enum": ["products", "stock", "orders", "shipping", "risk", "unsupported"]}}}, "required": ["intents"], "additionalProperties": False}
    messages = [
        {"role": "system", "content": "Classify shop request topics. Return only JSON with intents: products, stock, orders, shipping, risk, unsupported. Include every requested topic. Use unsupported for unrelated requests. Do not answer or take actions."},
        {"role": "user", "content": "Show products, stock and recent orders"}]
    started = perf_counter()
    result=invoke_json(messages,schema,settings=settings,max_tokens=48)
    print(json.dumps({'seconds':round(perf_counter()-started,3),'classification':result,'provider':'groq'}))
