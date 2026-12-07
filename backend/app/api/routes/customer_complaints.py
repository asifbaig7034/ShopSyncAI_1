"""UC-3 owner-only complaint queue; no customer message content in the feed."""

from fastapi import APIRouter, Depends, Request

from ...application.services.complaint_service import list_complaints
from ...core.security import require_real_owner
from ...infrastructure.db.mongo import database_for_request


router = APIRouter(prefix="/api/customer-complaints", tags=["UC-3: Customer Complaints"])


@router.get("")
def inbox_complaints(request: Request, owner: dict = Depends(require_real_owner)) -> dict:
    return {"items": list_complaints(database_for_request(request), owner)}
