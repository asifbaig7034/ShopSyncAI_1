"""TCS COD 1.0.0, using the merchant-supplied OpenAPI contract.

No booking retries: an interrupted response may already have created a CN.
"""
from contextlib import nullcontext
from decimal import Decimal
import re
import httpx

BASE = "https://api.tcscourier.com/production/v1/cod"

class TCSError(Exception):
    pass

class TCSUncertain(TCSError):
    pass


def missing(settings):
    values = {"TCS_CLIENT_KEY":settings.tcs_client_key.get_secret_value(),
              "TCS_USERNAME":settings.tcs_username,
              "TCS_PASSWORD":settings.tcs_password.get_secret_value(),
              "TCS_COST_CENTER_CODE":settings.tcs_cost_center_code,
              "TCS_ORIGIN_CITY":settings.tcs_origin_city}
    return [name for name,value in values.items() if not value.strip()]


def _request(settings,method,path,*,client=None,**kwargs):
    if missing(settings):
        raise TCSError("TCS setup incomplete: " + ", ".join(missing(settings)))
    context = nullcontext(client) if client is not None else httpx.Client(timeout=httpx.Timeout(20,connect=5),follow_redirects=False,trust_env=False)
    try:
        with context as session:
            response=session.request(method,BASE+path,headers={"X-IBM-Client-Id":settings.tcs_client_key.get_secret_value()},**kwargs)
        if response.status_code >= 500 or response.status_code in (408,429):
            raise TCSUncertain("TCS outcome is uncertain. Check the merchant portal before another attempt.")
        if response.status_code != 200:
            raise TCSError("TCS rejected the request (HTTP " + str(response.status_code) + "). Check merchant access and input values.")
        body=response.json()
        if not isinstance(body,dict):
            raise ValueError()
        status=body.get("returnStatus",body if "code" in body else {})
        if status and str(status.get("code")) != "0200":
            if str(status.get("code")) in ("0408","0500"):
                raise TCSUncertain("TCS could not confirm the outcome. Check the merchant portal.")
            raise TCSError("TCS rejected the request (code " + str(status.get("code")) + "). Check the merchant portal.")
        return body
    except (httpx.HTTPError,ValueError,TypeError):
        raise TCSUncertain("TCS response unavailable. Check the merchant portal before retrying a booking.") from None


def book(settings,order,*,destination_city,email,weight,pieces,client=None):
    payload={"userName":settings.tcs_username,"password":settings.tcs_password.get_secret_value(),
        "costCenterCode":settings.tcs_cost_center_code,"consigneeName":order["customer_name"],
        "consigneeAddress":order["delivery_address"],"consigneeMobNo":order["customer_phone"],
        "consigneeEmail":email,"originCityName":settings.tcs_origin_city,
        "destinationCityName":destination_city,"weight":weight,"pieces":pieces,
        "codAmount":str((Decimal(order["total_cents"])/100).quantize(Decimal("0.01"))) if order["payment_method"]=="COD" else "0.00",
        "customerReferenceNo":order["id"],"services":"O","fragile":"No",
        "productDetails":", ".join(str(i.get("name","")) for i in order.get("items",[]))[:500],
        "remarks":"ShopSync order " + order["id"],"insuranceValue":0}
    result=_request(settings,"POST","/create-order",client=client,json=payload)
    cn=str(result.get("CN", "")).strip()
    if not re.fullmatch(r"[A-Za-z0-9-]{4,60}",cn):
        raise TCSUncertain("TCS did not return a valid consignment number. Check the merchant portal.")
    return cn


def track(settings,reference,*,client=None):
    return _request(settings,"GET","/track-order",client=client,params={"userName":settings.tcs_username,"password":settings.tcs_password.get_secret_value(),"referenceNo":reference})


def cancel(settings,consignment,*,client=None):
    result=_request(settings,"PUT","/cancel-order",client=client,json={"userName":settings.tcs_username,"password":settings.tcs_password.get_secret_value(),"consignmentNumber":consignment})
    # Cancellation has no CN; demand the explicit business success envelope.
    if result.get("returnStatus",result).get("code") != "0200":
        raise TCSUncertain("TCS cancellation was not explicitly confirmed. Check the merchant portal.")
    return result
