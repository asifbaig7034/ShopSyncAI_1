"""Choose and reuse the owner-request graph's checkpoint store per database.

Real MongoDB keeps LangGraph checkpoints across backend restarts. The explicitly
local Mongo-compatible demo uses only in-process checkpoints; a restart resets
its graph state just as it resets the demo database.
"""

from __future__ import annotations

from threading import RLock
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from pymongo import MongoClient


_cache_lock = RLock()
# A strong database reference prevents its id being reused for a different DB.
# The cache also owns the checkpointer so paused runs remain available when a
# graph is rebuilt (for example, to simulate a process restart in tests).
_graphs: dict[int, tuple[Any, Any, Any]] = {}


def _checkpointer_for_db(db: Any) -> Any:
    client = getattr(db, "client", None)
    if isinstance(client, MongoClient):
        try:
            from langgraph.checkpoint.mongodb import MongoDBSaver
        except ImportError as exc:
            raise RuntimeError(
                "Install langgraph-checkpoint-mongodb to persist owner reviews in MongoDB."
            ) from exc
        return MongoDBSaver(
            client,
            db_name=db.name,
            checkpoint_collection_name="owner_graph_checkpoints",
            writes_collection_name="owner_graph_writes",
        )
    return InMemorySaver()


def graph_for_db(db: Any, *, fresh: bool = False) -> Any:
    """Return a graph bound to ``db``; ``fresh`` rebuilds with the same saver.

    Using one graph/checkpointer per DB also isolates separate injected test
    databases. In-memory demo checkpoints are intentionally not durable.
    """
    with _cache_lock:
        key = id(db)
        entry = _graphs.get(key)
        if entry is not None and entry[0] is db and not fresh:
            return entry[1]
        checkpointer = entry[2] if entry is not None and entry[0] is db else _checkpointer_for_db(db)
        # Import inside the function so coordinator may use graph_for_db from
        # its public entrypoints without creating a module import cycle.
        from .coordinator import build_owner_request_graph

        graph = build_owner_request_graph(checkpointer=checkpointer)
        _graphs[key] = (db, graph, checkpointer)
        return graph
