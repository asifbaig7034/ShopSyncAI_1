"""Opt-in, data-minimized LangSmith traces for owner-request LangGraph runs.

The graph's runtime state can contain owner, order and customer information.
Every LangSmith run hides inputs, outputs and metadata before transmission;
node names, statuses and timing remain available for diagnosing agent paths.
"""

from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
from typing import Iterator

from langsmith import Client, tracing_context

from backend.app.core.config import get_settings
from backend.app.infrastructure.integrations.llm import _synthetic_text


@lru_cache(maxsize=2)
def _private_client(api_key: str) -> Client:
    return Client(
        api_key=api_key,
        hide_inputs=True,
        hide_outputs=True,
        hide_metadata=True,
        omit_traced_runtime_info=True,
    )


@contextmanager
def owner_graph_tracing(*, demo_owner: bool = False, message: str = "") -> Iterator[None]:
    """Trace graph nodes only with explicit key and privacy-safe client.

    Explicitly disable ambient LangSmith tracing when not configured, even if
    an unrelated process environment has LANGSMITH_TRACING enabled.
    """
    settings = get_settings()
    api_key = settings.langsmith_api_key.get_secret_value().strip()
    # Even a configured LangSmith account must not receive real-owner requests
    # or prompts with obvious private data. The synthetic gate is deliberately
    # conservative; explicit tracing still hides all standard trace content.
    if (not settings.langsmith_tracing or not api_key or not settings.demo_mode
            or not demo_owner or _synthetic_text(message) is None):
        with tracing_context(enabled=False):
            yield
        return
    try:
        client = _private_client(api_key)
    except Exception:
        # Observability must not prevent the owner's request from running.
        # Disable ambient tracing as well: a default client could leak data.
        with tracing_context(enabled=False):
            yield
        return
    with tracing_context(
        enabled=True,
        client=client,
        project_name=settings.langsmith_project,
    ):
        yield
