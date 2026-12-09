"""Owner-authorized production TCS COD booking and reference tracking."""
from fastapi import APIRouter,Depends,HTTPException
from typing import Literal
from pydantic import BaseModel,Field,ConfigDict
from ...core.config import get_settings
from ...core.security import require_real_owner
from ...application.services import order_service
from ...infrastructure.integrations import courier

router=APIRouter(tags=["TCS courier"])

class Booking(BaseModel):
    model_config=ConfigDict(extra="forbid",str_strip_whitespace=True)
    destination_city:str=Field(min_length=2,max_length=80)
    email:str=Field(min_length=5,max_length=254,pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    weight:float=Field(gt=0,le=100)
    pieces:int=Field(ge=1,le=100)

def engine(owner):
    return order_service.service_for_owner(owner)

def call(owner,name,*args,**kwargs):
    try:
        return getattr(engine(owner),name)(*args,**kwargs)
    except order_service.OrderError as exc:
        raise HTTPException(exc.status,exc.message) from None

@router.get("/api/integrations/tcs/status")
def status(owner:dict=Depends(require_real_owner)):
    missing=courier.missing(get_settings())
    return {"ready":not missing,"missing":missing,"environment":"production","product":"COD 1.0.0"}

@router.post("/api/orders/{order_id}/tcs/book")
def book(order_id:str,payload:Booking,owner:dict=Depends(require_real_owner)):
    settings=get_settings()
    missing=courier.missing(settings)
    if missing:
        raise HTTPException(503,"Configure private server values: "+", ".join(missing))
    order=call(owner,"reserve_tcs_booking",order_id)
    try:
        cn=courier.book(settings,order,**payload.model_dump())
    except courier.TCSError as exc:
        # A rejected/uncertain attempt is not automatically retried: confirm
        # the original reference in the merchant portal before resolving it.
        call(owner,"finish_tcs_booking",order_id)
        raise HTTPException(502,str(exc)) from None
    return call(owner,"finish_tcs_booking",order_id,cn)

@router.get("/api/orders/{order_id}/tcs/track")
def track(order_id:str,owner:dict=Depends(require_real_owner)):
    order=call(owner,"get_order",order_id)
    if not order.get("courier_shipment"):
        raise HTTPException(404,"No TCS shipment attempt exists for this order.")
    try:
        response=courier.track(get_settings(),order_id)
    except courier.TCSError as exc:
        raise HTTPException(502,str(exc)) from None
    # The COD schema supplies shipment details, not scan history or delivery
    # proof. Return only the documented fields that the owner needs.
    details=response.get("cnDetail",[])
    return {"reference":order_id,"shipments":[{key:row.get(key) for key in ("consignmentNumber","origin","destination","service","remarks")} for row in details if isinstance(row,dict)]}

@router.post("/api/orders/{order_id}/tcs/cancel")
def cancel(order_id:str,owner:dict=Depends(require_real_owner)):
    if courier.missing(get_settings()):
        raise HTTPException(503,"TCS merchant configuration is incomplete.")
    cn=call(owner,"reserve_tcs_cancel",order_id)
    try:
        courier.cancel(get_settings(),cn)
    except courier.TCSError as exc:
        call(owner,"finish_tcs_cancel",order_id,rejected=not isinstance(exc,courier.TCSUncertain))
        raise HTTPException(502,str(exc)) from None
    return call(owner,"finish_tcs_cancel",order_id,True)


@router.post("/api/orders/{order_id}/tcs/reconcile")
def reconcile(order_id:str,owner:dict=Depends(require_real_owner)):
    order=call(owner,"get_order",order_id)
    shipment=order.get("courier_shipment")
    if not shipment or shipment["status"] not in ("BOOKING","UNCERTAIN") or shipment["consignment"]:
        raise HTTPException(409,"Only an unresolved original booking can be reconciled by reference.")
    try:
        response=courier.track(get_settings(),order_id)
    except courier.TCSError as exc:
        raise HTTPException(502,str(exc)) from None
    import re
    matches=[str(row.get("consignmentNumber","")).strip() for row in response.get("cnDetail",[])
             if isinstance(row,dict) and row.get("customerRefernceNumber")==order_id]
    if len(matches)!=1 or not re.fullmatch(r"[A-Za-z0-9-]{4,60}",matches[0]):
        raise HTTPException(409,"TCS has not returned one matching reference and CN. Keep this order on hold and contact TCS support.")
    return call(owner,"finish_tcs_booking",order_id,matches[0])


class CancellationResolution(BaseModel):
    model_config=ConfigDict(extra="forbid",str_strip_whitespace=True)
    outcome:Literal["active","cancelled"]
    evidence:str=Field(min_length=10,max_length=500)

@router.post("/api/orders/{order_id}/tcs/resolve-cancellation")
def resolve_cancellation(order_id:str,payload:CancellationResolution,owner:dict=Depends(require_real_owner)):
    return call(owner,"resolve_tcs_cancellation",order_id,payload.outcome,payload.evidence)
