"""Owner-only, exact chat commands for the agents installed in this build.

The authenticated API handles switches outside replayable LangGraph nodes.
Only real handler codes are configurable; a named but unavailable agent is
never represented as enabled simply because a chat message mentioned it.
"""

from __future__ import annotations

import hashlib
import re

from ...api.schemas.account import OwnerSettingsUpdate
from ..services.account_service import (
    SettingsUpdateConflict, public_owner_settings, update_owner_settings,
)
from .clarification import clear_pending, get_or_create_session


_STATUS = re.compile(
    r"(?:show|list|display)\s+(?:my\s+)?(?:agent|agents)\s+(?:status|settings)"
    r"|(?:agents?\s+ka\s+status\s+(?:dikhao|dikhayo|batao))"
    r"|(?:which\s+agents?\s+are\s+enabled)", re.I,
)
_ACTION = re.compile(
    r"(?P<verb>enable|disable)\s+(?P<name>.+?)(?:\s+agent)?"
    r"|(?P<after_name>.+?)(?:\s+agent)?\s+(?P<after_verb>enable|disable)"
    r"(?:\s+(?:karo|kar\s+do|kardo))?", re.I,
)
_POSSIBLE = re.compile(
    r"^(?:enable|disable|turn\s+on|turn\s+off)\b|"
    r"\b(?:agent|orchestrator)\b.{0,90}\b(?:enable|disable)\b", re.I,
)
_ALIASES = {
    "customer and commerce": ("customer_commerce", "Customer & Commerce"),
    "customer commerce": ("customer_commerce", "Customer & Commerce"),
    "customer": ("customer_commerce", "Customer & Commerce"),
    "supply chain and operations": ("inventory_logistics", "Supply Chain & Operations"),
    "supply chain operations": ("inventory_logistics", "Supply Chain & Operations"),
    "supply chain": ("inventory_logistics", "Supply Chain & Operations"),
    "inventory and logistics": ("inventory_logistics", "Supply Chain & Operations"),
    "inventory logistics": ("inventory_logistics", "Supply Chain & Operations"),
}
_NOT_INSTALLED = {
    "social media", "risk trust sustainability", "risk trust and sustainability",
    "financial pricing", "financial and pricing", "growth marketplace",
    "growth and marketplace", "orchestrator",
}
_KEY = re.compile(r"[A-Za-z0-9_-]{8,100}\Z")


class ChatAgentSettingsError(Exception):
    def __init__(self, message: str, status: int = 409):
        self.status = status
        super().__init__(message)


def _normalized(value: str) -> str:
    text = " ".join(value.strip().casefold().replace("&", " and ").split())
    return re.sub(r"\s+agent$", "", text)


def _parse(message: str) -> tuple[str, bool | None, str | None] | None:
    text = " ".join(message.strip().rstrip(".!? ").split())
    if _STATUS.fullmatch(text):
        return "status", None, None
    match = _ACTION.fullmatch(text)
    if match:
        verb = match.group("verb") or match.group("after_verb")
        name = _normalized(match.group("name") or match.group("after_name"))
        if name in _ALIASES:
            return _ALIASES[name][0], verb.casefold() == "enable", None
        if name in _NOT_INSTALLED:
            return "unavailable", None, name
        return "unknown", None, name
    return ("unknown", None, None) if _POSSIBLE.search(text) else None


def _response(conversation_id: str, reply: str, *, clarify: bool = False) -> dict:
    return {
        "conversation_id": conversation_id, "reply": reply,
        "routed_agents": [], "needs_clarification": clarify,
        "mode": "owner-command", "routing_seconds": 0.0,
        "warnings": [], "approval_request_id": None, "pending_review": None,
    }


def try_owner_agent_settings(db, owner: dict, conversation_id: str | None,
                             message: str, *, client_request_id: str | None) -> dict | None:
    """Show available agents or atomically save one exact owner-directed switch."""
    parsed = _parse(message)
    if parsed is None:
        return None
    if owner.get("role") != "owner" or owner.get("demo") is not False:
        raise ChatAgentSettingsError("Sign in as the real business owner to change agents.", 403)
    owner_id = str(owner["_id"])
    try:
        session = get_or_create_session(db, owner_id, conversation_id)
    except ValueError as exc:
        raise ChatAgentSettingsError(str(exc), 404) from exc
    key, enabled, unknown = parsed
    if key == "unknown":
        return _response(session["_id"],
            "Choose one installed agent: Enable Customer & Commerce agent, "
            "or Disable Supply Chain & Operations agent. Nothing changed.", clarify=True)
    if key == "unavailable":
        return _response(session["_id"],
            f"{unknown.title()} is not installed as a working agent in this build. "
            "Nothing changed. Available: Customer & Commerce and Supply Chain & Operations.",
            clarify=True)
    if key == "status":
        current = db.owners.find_one({"_id": owner["_id"], "role": "owner", "demo": False})
        if current is None:
            raise ChatAgentSettingsError("Owner account is unavailable.", 403)
        switches = public_owner_settings(current)["agent_settings"]
        return _response(session["_id"],
            f"Customer & Commerce: {'enabled' if switches['customer_commerce'] else 'disabled'}.\n"
            f"Supply Chain & Operations: {'enabled' if switches['inventory_logistics'] else 'disabled'}.\n"
            "Other named agents have no working handler in this build.")
    if not isinstance(client_request_id, str) or not _KEY.fullmatch(client_request_id):
        raise ChatAgentSettingsError("A stable chat request reference is needed to change agent settings.", 400)
    name = "Customer & Commerce" if key == "customer_commerce" else "Supply Chain & Operations"
    action_key = hashlib.sha256((owner_id + "\x00" + client_request_id).encode()).hexdigest()
    payload = OwnerSettingsUpdate(agent_settings={key: enabled})
    try:
        saved = update_owner_settings(
            db, owner, payload, action_key=action_key,
            action_payload=f"{key}:{int(enabled)}",
        )
    except SettingsUpdateConflict as exc:
        raise ChatAgentSettingsError(str(exc), 409) from exc
    if saved is None:
        raise ChatAgentSettingsError("Owner account is unavailable.", 403)
    clear_pending(db, session)
    action = "enabled" if enabled else "disabled"
    current = public_owner_settings(saved)["agent_settings"][key]
    note = ("Another owner action changed this setting later. "
            if current != enabled else "")
    return _response(session["_id"],
        f"This request set {name} agent to {action} when saved. "
        + note + "Run 'Show agent status' to see the current settings.")
