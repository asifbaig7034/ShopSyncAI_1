"""Retired provider module; legacy callers use the centralized Groq classifier."""
from .llm import classify_owner_request


def classify_local_request(message, settings=None, *, warmup=False):
    return classify_owner_request(message)
