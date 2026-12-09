"""UC-1 remaining account connections, with explicit sandbox/live status."""
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from ...application.services.integration_service import _fernet, EncryptionUnavailable
from ...core.config import get_settings
from ...core.security import require_real_owner
from ...infrastructure.db.mongo import database_for_request

router = APIRouter(prefix="/api/setup/connections", tags=["UC-1: System connections"])
Provider = Literal["facebook", "instagram", "courier", "payment"]
PROVIDERS = ("facebook", "instagram", "courier", "payment")


class Connect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["sandbox", "live"] = "sandbox"
    page_id: str = Field(default="", max_length=25, pattern=r"^$|^[0-9]{5,25}$")
    access_token: SecretStr = SecretStr("")


def public_connection(owner, provider):
    record = owner.get("service_connections", {}).get(provider, {})
    return {"provider": provider, "status": record.get("status", "not_connected"),
            "mode": record.get("mode"), "display_name": record.get("display_name"),
            "connected_at": record.get("connected_at")}


@router.get("")
def connections(owner: dict = Depends(require_real_owner)):
    return {"items": [public_connection(owner, provider) for provider in PROVIDERS]}


@router.post("/meta/discover")
def discover_meta(request: Request, owner: dict = Depends(require_real_owner)):
    """Use the private environment token; credentials never reach the browser."""
    settings = get_settings()
    token = settings.meta_access_token.get_secret_value().strip()
    if not token:
        raise HTTPException(503, "META_ACCESS_TOKEN is not configured on the server.")
    try:
        with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client:
            response = client.get(f"https://graph.facebook.com/{settings.meta_graph_version}/me/accounts", params={"fields": "id,name,access_token,instagram_business_account{id,username}", "limit": 100}, headers={"Authorization": "Bearer " + token})
        if response.status_code != 200:
            raise HTTPException(422, "Meta refused account discovery. Check token validity and Page permissions.")
        body = response.json()
        pages = body.get("data") if isinstance(body, dict) else None
        if not isinstance(pages, list):
            raise ValueError()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "Meta account discovery is unavailable.") from None
    # Do not silently select an arbitrary business when several are accessible.
    if len(pages) != 1:
        return {"connected": [], "message": f"Found {len(pages)} accessible Pages. Use the existing Page connection form to select your business."}
    page = pages[0]
    page_token = page.get("access_token") or token
    linked = [connect("facebook", Connect(mode="live", page_id=str(page["id"]), access_token=page_token), request, owner)]
    if page.get("instagram_business_account"):
        linked.append(connect("instagram", Connect(mode="live", page_id=str(page["id"]), access_token=page_token), request, owner))
    return {"connected": linked, "message": "Accessible business accounts connected with encrypted server credentials."}


@router.post("/{provider}")
def connect(provider: Provider, payload: Connect, request: Request, owner: dict = Depends(require_real_owner)):
    settings = get_settings()
    status, label = "connected_sandbox", f"Local {provider} sandbox"
    token = payload.access_token.get_secret_value()
    encrypted = None
    if payload.mode == "sandbox":
        if not settings.demo_mode:
            raise HTTPException(409, "Local sandbox connections are disabled.")
    else:
        if provider not in ("facebook", "instagram"):
            raise HTTPException(422, "Choose the local sandbox here. Provider-backed payment uses the Safepay test adapter in Settings.")
        if not payload.page_id or not 20 <= len(token) <= 4096:
            raise HTTPException(422, "Enter the Facebook Page ID and its access token.")
        try:
            cipher = _fernet(settings)
        except EncryptionUnavailable:
            raise HTTPException(503, "The server credential encryption key is unavailable.") from None
        fields = "id,name" + (",instagram_business_account{id,username}" if provider == "instagram" else "")
        try:
            # Fixed provider host, bearer header, no redirects/proxy or error
            # bodies. Read access does not claim messaging/publishing access.
            with httpx.Client(timeout=8, follow_redirects=False, trust_env=False) as client:
                response = client.get(f"https://graph.facebook.com/{settings.meta_graph_version}/{payload.page_id}",
                                      params={"fields": fields}, headers={"Authorization": "Bearer " + token})
            if response.status_code != 200:
                raise ValueError()
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError()
            if str(result.get("id")) != payload.page_id:
                raise ValueError()
            account = result.get("instagram_business_account") if provider == "instagram" else result
            if not isinstance(account, dict) or not account.get("id"):
                raise ValueError()
            label = str(account.get("username") or account.get("name") or account["id"])[:100]
            encrypted = cipher.encrypt(token.encode()).decode("ascii")
            status = "read_access_verified"
        except (httpx.HTTPError, ValueError, TypeError):
            raise HTTPException(422, "Account verification failed. Check Page ownership, token permissions and the linked Instagram business account.") from None
    record = {"mode": payload.mode, "status": status, "display_name": label,
              "page_id": payload.page_id, "token_ciphertext": encrypted,
              "connected_at": datetime.now(timezone.utc).isoformat()}
    database = database_for_request(request)
    database.owners.update_one({"_id": owner["_id"], "role": "owner", "demo": False}, {
        "$set": {f"service_connections.{provider}": record},
        "$push": {"settings_audit": {"$each": [{"id": uuid4().hex, "created_at": record["connected_at"],
                      "changes": [f"integrations.{provider}.connected"]}], "$slice": -100}},
    })
    return public_connection({"service_connections": {provider: record}}, provider)


@router.delete("/{provider}")
def disconnect(provider: Provider, request: Request, owner: dict = Depends(require_real_owner)):
    database_for_request(request).owners.update_one({"_id": owner["_id"], "role": "owner", "demo": False}, {
        "$unset": {f"service_connections.{provider}": ""},
        "$push": {"settings_audit": {"$each": [{"id": uuid4().hex, "created_at": datetime.now(timezone.utc).isoformat(),
                     "changes": [f"integrations.{provider}.disconnected"]}], "$slice": -100}},
    })
    return {"provider": provider, "status": "not_connected"}
