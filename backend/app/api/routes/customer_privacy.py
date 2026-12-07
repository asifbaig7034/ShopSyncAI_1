"""Owner-only local erasure of a UC-3 customer thread and its profile."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ...application.services.customer_privacy import (
    CustomerDataBusy, CustomerDataNotFound, erase_customer_data,
)
from ...core.security import require_real_owner
from ...infrastructure.db.mongo import database_for_request


router = APIRouter(tags=["UC-3: Customer Privacy"])


class EraseCustomerRequest(BaseModel):
    confirmation: Literal["ERASE"]
    acknowledge_uncertain_delivery: bool = False


@router.post("/api/conversations/{conversation_id}/erase")
def erase_customer_conversation(conversation_id: str, payload: EraseCustomerRequest,
                                request: Request, owner: dict = Depends(require_real_owner)) -> dict:
    try:
        return erase_customer_data(
            database_for_request(request), owner, conversation_id,
            acknowledge_uncertain_delivery=payload.acknowledge_uncertain_delivery,
        )
    except CustomerDataNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except CustomerDataBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
