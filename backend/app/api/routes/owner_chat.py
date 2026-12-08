"""Owner-only endpoints; orchestration remains in the application layer."""

from __future__ import annotations

from contextlib import ExitStack
import re

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request

from ...application.orchestrator.coordinator import process_owner_request
from ...application.orchestrator.chat_action_receipts import (
    ChatRequestConflict, fail as fail_chat_request, finish as finish_chat_request,
    record_direct, reserve as reserve_chat_request,
)
from ...application.orchestrator.chat_order_decisions import ChatOrderError, try_owner_order_decision
from ...application.orchestrator.chat_inventory_updates import ChatInventoryError, try_owner_inventory_update
from ...application.orchestrator.chat_agent_settings import ChatAgentSettingsError, try_owner_agent_settings
from ...application.orchestrator.conversation_list import list_owner_conversations, rename_owner_conversation
from ...application.orchestrator.review_service import (
    OwnerReviewConflict, get_pending_review, owner_agent_traces,
    owner_checkpoint_history, owner_checkpoint_detail, resume_owner_graph_request,
)
from ...application.services.owner_action_decisions import (
    OwnerActionError, decide_owner_action, list_owner_action_approvals,
)
from ...application.services.owner_chat_customer_actions import (
    OwnerCustomerActionError, sanitize_owner_chat_customer_result,
    try_owner_customer_action,
)
from ...application.services import customer_service
from ...core.security import require_owner, require_real_owner
from ...infrastructure.db.mongo import database_for_request
from ...infrastructure.db.repositories import history_for_owner
from ..schemas.chat import (OwnerActionDecisionRequest, OwnerChatHistoryResponse,
                            OwnerChatRequest, OwnerChatResponse, OwnerChatResumeRequest,
                            OwnerChatRenameRequest)


router = APIRouter(prefix="/api/owner/chat", tags=["UC-2: Owner Orchestrator Chat"])


_CUSTOMER_ID = re.compile(r"\b[a-fA-F0-9]{32}\b")


def _customer_response_targets(response: dict, message: str) -> list[str]:
    """Include IDs in malformed commands: their raw text may need erasure too."""
    targets = {row.get("conversation_id") for row in response.get("customer_cases", [])
               if isinstance(row, dict) and isinstance(row.get("conversation_id"), str)}
    if isinstance(response.get("customer_reply_target"), str):
        targets.add(response["customer_reply_target"])
    targets.update(match.group().lower() for match in _CUSTOMER_ID.finditer(message))
    return sorted(targets)


def _persist_customer_response(db, owner_id: str, receipt_id: str | None,
                               response: dict, message: str,
                               client_request_id: str | None) -> dict:
    """Serialize response writes with customer erasure in our single-worker store.

    Erasure takes the same customer lock. Either erasure scrubs the completed
    owner-chat run/receipt, or the tombstone is visible before both are saved.
    """
    targets = _customer_response_targets(response, message)
    with ExitStack() as stack:
        for cid in targets:
            stack.enter_context(customer_service._lock_for(cid))
        safe = sanitize_owner_chat_customer_result(db, owner_id, response)
        structured_targets = {
            case.get("conversation_id") for case in response.get("customer_cases", [])
            if isinstance(case, dict)
        }
        structured_targets.add(response.get("customer_reply_target"))
        erased_command = False
        for cid in _CUSTOMER_ID.findall(message):
            marker = db.customer_erasure_tombstones.find_one({
                "_id": cid.lower(), "owner_id": owner_id,
            }, {"status": 1})
            if marker and (marker.get("status") == "erasing" or
                           cid.lower() not in structured_targets):
                erased_command = True
                break
        # The original request can contain a reply body and can become the
        # initial sidebar title. Keep it only in the receipt's SHA-256 digest.
        recorded_message = "Customer data erased" if safe is not response or erased_command else message
        record_direct(db, owner_id, safe, recorded_message, client_request_id)
        finish_chat_request(db, receipt_id, owner_id, safe)
        return safe


def _cached_customer_response(db, owner_id: str, receipt_id: str | None,
                              response: dict, message: str) -> dict:
    """A cached retry must not reveal an erased case when cleanup is ongoing."""
    with ExitStack() as stack:
        for cid in _customer_response_targets(response, message):
            stack.enter_context(customer_service._lock_for(cid))
        safe = sanitize_owner_chat_customer_result(db, owner_id, response)
        if safe is not response and receipt_id is not None:
            db.owner_chat_requests.update_one({
                "_id": receipt_id, "owner_id": owner_id, "status": "completed",
            }, {"$set": {"response": safe}})
        return safe


@router.post("", response_model=OwnerChatResponse)
def send_owner_request(
    payload: OwnerChatRequest,
    request: Request,
    owner: dict = Depends(require_owner),
) -> OwnerChatResponse:
    db, owner_id = database_for_request(request), str(owner["_id"])
    receipt_id = None
    try:
        receipt_id, stable_conversation_id, previous = reserve_chat_request(
            db, owner_id, payload.conversation_id, payload.message,
            payload.client_request_id, review_agents=payload.review_agents,
        )
        if previous is not None:
            if previous.get("mode") == "owner-chat-customer":
                previous = _cached_customer_response(db, owner_id, receipt_id,
                                                     previous, payload.message)
            return OwnerChatResponse.model_validate(previous)
        # Owner-written customer replies and explicit risk decisions are
        # performed at this authenticated API boundary. Replaying LangGraph
        # nodes must never deliver messages or confirm an order.
        response = try_owner_customer_action(
            db, owner, stable_conversation_id, payload.message,
            client_request_id=payload.client_request_id,
        )
        if response is None:
            response = try_owner_order_decision(
                db, owner, stable_conversation_id, payload.message,
            )
        if response is None:
            response = try_owner_inventory_update(
                db, owner, stable_conversation_id, payload.message,
                client_request_id=payload.client_request_id,
            )
        if response is None:
            response = try_owner_agent_settings(
                db, owner, stable_conversation_id, payload.message,
                client_request_id=payload.client_request_id,
            )
        if response is not None:
            if response.get("mode") == "owner-chat-customer":
                response = _persist_customer_response(db, owner_id, receipt_id,
                    response, payload.message, payload.client_request_id)
            else:
                record_direct(db, owner_id, response, payload.message, payload.client_request_id)
                finish_chat_request(db, receipt_id, owner_id, response)
        else:
            if not any(owner.get("agent_settings", {}).values()):
                raise HTTPException(status_code=409,
                                    detail="Enable at least one agent before sending a request.")
            response = process_owner_request(
                db, owner_id, payload.message, stable_conversation_id,
                review_agents=payload.review_agents,
            )
            finish_chat_request(db, receipt_id, owner_id, response)
    except OwnerReviewConflict as exc:
        fail_chat_request(db, receipt_id, owner_id)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        fail_chat_request(db, receipt_id, owner_id)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except (ChatOrderError, ChatInventoryError, ChatAgentSettingsError, OwnerCustomerActionError) as exc:
        fail_chat_request(db, receipt_id, owner_id)
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except ChatRequestConflict as exc:
        fail_chat_request(db, receipt_id, owner_id)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except HTTPException:
        fail_chat_request(db, receipt_id, owner_id)
        raise
    except Exception:
        fail_chat_request(db, receipt_id, owner_id)
        raise
    return OwnerChatResponse.model_validate(response)


@router.post("/resume", response_model=OwnerChatResponse)
def resume_owner_review(payload: OwnerChatResumeRequest, request: Request,
                        owner: dict = Depends(require_owner)) -> OwnerChatResponse:
    try:
        result = resume_owner_graph_request(
            database_for_request(request), str(owner["_id"]), payload.conversation_id,
            payload.decision, payload.edited_text, payload.agent_code,
        )
    except OwnerReviewConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return OwnerChatResponse.model_validate(result)


@router.get("/conversations")
def owner_conversations(request: Request,
                        limit: int = Query(default=50, ge=1, le=100),
                        offset: int = Query(default=0, ge=0, le=100000),
                        owner: dict = Depends(require_owner)) -> dict:
    return list_owner_conversations(
        database_for_request(request), str(owner["_id"]), limit=limit, offset=offset,
    )


@router.patch("/conversations/{conversation_id}")
def rename_owner_chat(payload: OwnerChatRenameRequest, request: Request,
                      conversation_id: str = Path(min_length=1, max_length=100),
                      owner: dict = Depends(require_owner)) -> dict:
    renamed = rename_owner_conversation(
        database_for_request(request), str(owner["_id"]), conversation_id, payload.title,
    )
    if renamed is None:
        raise HTTPException(status_code=404, detail="Owner conversation does not exist.")
    return renamed


@router.get("/approvals")
def owner_action_approvals(request: Request,
                           conversation_id: str = Query(min_length=1, max_length=100),
                           owner: dict = Depends(require_owner)) -> dict:
    return list_owner_action_approvals(database_for_request(request), owner, conversation_id)


@router.post("/approvals/{approval_id}/decision")
def owner_action_decision(payload: OwnerActionDecisionRequest, request: Request,
                          approval_id: str = Path(min_length=24, max_length=24),
                          owner: dict = Depends(require_real_owner)) -> dict:
    """Action approval performs UC-4 ledger writes; chat text approval never does."""
    try:
        return decide_owner_action(
            database_for_request(request), owner, approval_id,
            payload.decision, payload.reason,
        )
    except OwnerActionError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


@router.get("/pending")
def pending_owner_review(request: Request,
                         conversation_id: str = Query(min_length=1, max_length=100),
                         owner: dict = Depends(require_owner)) -> dict:
    try:
        return get_pending_review(database_for_request(request), str(owner["_id"]), conversation_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/traces")
def owner_traces(request: Request,
                 conversation_id: str = Query(min_length=1, max_length=100),
                 owner: dict = Depends(require_owner)) -> dict:
    try:
        return owner_agent_traces(database_for_request(request), str(owner["_id"]), conversation_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/checkpoints")
def owner_checkpoints(request: Request,
                      conversation_id: str = Query(min_length=1, max_length=100),
                      owner: dict = Depends(require_owner)) -> dict:
    try:
        return owner_checkpoint_history(database_for_request(request), str(owner["_id"]), conversation_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/checkpoint")
def owner_checkpoint(request: Request,
                     conversation_id: str = Query(min_length=1, max_length=100),
                     run_id: str = Query(min_length=1, max_length=100),
                     checkpoint_id: str = Query(min_length=1, max_length=100),
                     owner: dict = Depends(require_owner)) -> dict:
    try:
        return owner_checkpoint_detail(
            database_for_request(request), str(owner["_id"]),
            conversation_id, run_id, checkpoint_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/history", response_model=OwnerChatHistoryResponse)
def read_owner_history(
    request: Request,
    conversation_id: str = Query(min_length=1, max_length=100),
    owner: dict = Depends(require_owner),
) -> OwnerChatHistoryResponse:
    rows = history_for_owner(database_for_request(request), str(owner["_id"]), conversation_id)
    return OwnerChatHistoryResponse(conversation_id=conversation_id, messages=rows)
