"""Central Groq model and validated model-call helpers for all agents."""
from __future__ import annotations

import json
import re
import time
from functools import lru_cache
from pydantic import SecretStr
from langchain_groq import ChatGroq
from groq import APIConnectionError, APIStatusError
from backend.app.core.config import get_settings


@lru_cache(maxsize=8)
def _configured_model(model: str, key: SecretStr, timeout: float):
    return ChatGroq(model=model, api_key=key, base_url="https://api.groq.com",
                    temperature=0, timeout=timeout, max_retries=0,
                    reasoning_format="parsed", reasoning_effort="low")


def get_llm(settings=None):
    """Reuse one centrally configured ChatGroq instance; never select another provider."""
    settings=settings or get_settings()
    if settings.llm_provider!='groq':raise ValueError('LLM_PROVIDER must be groq')
    key=settings.groq_api_key
    key=key if isinstance(key,SecretStr) else SecretStr(key or '')
    if not key.get_secret_value():raise ValueError('GROQ_API_KEY is not configured in backend/.env')
    return _configured_model(settings.groq_model,key,settings.groq_timeout_seconds)


def _options(settings, timeout, max_tokens):
    # Agent deadlines still bound individual calls; SDK retries are disabled so
    # existing agent/coordinator retry limits remain authoritative.
    return {'timeout':min(settings.groq_timeout_seconds,timeout) if timeout is not None else settings.groq_timeout_seconds,
            'max_completion_tokens':max(1024,max_tokens)}


def invoke_json(messages,schema,*,settings=None,timeout=None,max_tokens=250):
    settings=settings or get_settings()
    schema={'title':'shopsync_response',**schema}
    result=get_llm(settings).with_structured_output(schema,method='json_schema',strict=False).invoke(
        messages,**_options(settings,timeout,max_tokens))
    if not isinstance(result,dict):raise ValueError('Invalid structured model response')
    return result


def invoke_tools(messages,tools,*,settings=None,timeout=None,max_tokens=250):
    settings=settings or get_settings()
    model=get_llm(settings)
    if tools:model=model.bind_tools(tools,parallel_tool_calls=False)
    return model.invoke(messages,**_options(settings,timeout,max_tokens))


_ALLOWED = frozenset({"products", "stock", "shipping", "orders", "risk", "unsupported"})
# Keep HTTP classification within most of UC-2's three-second routing target;
# database and graph work need the remaining time. A cold or slow provider
# fails visibly and falls back to explicitly labelled local demo rules.
_ROUTING_BUDGET_SECONDS = 2.8
# Saved product/order IDs must not leave the machine via external classification.
_BUSINESS_ID = re.compile(r"(?i)\b(?:[0-9a-f]{16}|[0-9a-f]{32})\b")
_PRIVATE_HINTS = re.compile(
    r"(?i)(@|\b(?:phone|mobile|email|address|customer name|cnic|iban|card number|"
    r"transaction id|passport|deliver to|ship to|refund for|whatsapp number)\b|"
    r"\b\+?\d[\d\s().-]{6,}\d\b|\b[0-9a-f]{24}\b|(?:پتہ|فون|گھر|موبائل))"
)


def _synthetic_text(message: str) -> str | None:
    """Reject obvious personal data; this is NOT a guarantee of anonymization."""
    if not isinstance(message, str):
        return None
    text = message.strip()
    if not text or len(text) > 240 or "\n" in text or _PRIVATE_HINTS.search(text):
        return None
    if any(ord(char) < 32 for char in text):
        return None
    return text


def parse_intent_json(text: object) -> list[str] | None:
    """Accept only our allowlisted labels, regardless of LLM provider."""
    if not isinstance(text, str):
        return None
    try:
        decoded = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(decoded, dict) or set(decoded) != {"intents"}:
        return None
    intents = decoded["intents"]
    if (
        not isinstance(intents, list)
        or not intents
        or len(intents) > len(_ALLOWED)
        or any(not isinstance(label, str) or label not in _ALLOWED for label in intents)
    ):
        return None
    return list(dict.fromkeys(intents))



def classify_owner_request(message: str) -> tuple[list[str] | None,str]:
    settings=get_settings()
    if not settings.groq_api_key:return None,'unconfigured'
    cleaned=_synthetic_text(message)
    if cleaned is None:return None,'blocked'
    schema={'type':'object','properties':{'intents':{'type':'array','items':{'type':'string','enum':sorted(_ALLOWED)}}},'required':['intents'],'additionalProperties':False}
    messages=[{'role':'system','content':'Choose shop intents: products, stock, shipping, orders, risk, unsupported. Return only requested intents. Honor negation.'},
              {'role':'user','content':cleaned}]
    deadline=time.monotonic()+min(settings.groq_timeout_seconds,settings.agent_routing_budget_seconds)
    for attempt in range(2):
        remaining=deadline-time.monotonic()
        if remaining<.1:break
        try:
            result=invoke_json(messages,schema,settings=settings,timeout=remaining,max_tokens=40)
            intents=parse_intent_json(json.dumps(result))
            return (intents,'groq') if intents else (None,'failed')
        except APIStatusError as error:
            if error.status_code not in (408,429,500,502,503,504):return None,'failed'
        except (APIConnectionError,TimeoutError,OSError):pass
        except (ValueError,TypeError):return None,'failed'
        if attempt==0 and deadline-time.monotonic()>.15:time.sleep(.05)
    return None,'failed'
