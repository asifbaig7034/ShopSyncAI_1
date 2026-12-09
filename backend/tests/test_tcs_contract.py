import httpx
import pytest
from pydantic import SecretStr
from backend.app.core.config import Settings
from backend.app.infrastructure.integrations import courier


def settings():
    return Settings(_env_file=None, tcs_client_key=SecretStr("client-test"), tcs_username="merchant", tcs_password=SecretStr("password-test"), tcs_cost_center_code="C001", tcs_origin_city="Karachi")


def test_exact_cod_contract_and_minor_units():
    def handler(request):
        import json
        data=json.loads(request.content)
        assert request.url == "https://api.tcscourier.com/production/v1/cod/create-order"
        assert request.headers["X-IBM-Client-Id"] == "client-test"
        assert data["userName"] == "merchant"
        assert data["codAmount"] == "123.45"
        assert data["customerReferenceNo"] == "ORDER1"
        return httpx.Response(200,json={"returnStatus":{"code":"0200"},"CN":"123456789"})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert courier.book(settings(),{"id":"ORDER1","customer_name":"Buyer","customer_phone":"923001234567","delivery_address":"Street 1","payment_method":"COD","total_cents":12345}, destination_city="Lahore",email="buyer@example.com",weight=1,pieces=1,client=client) == "123456789"


def test_business_failure_is_not_success():
    with httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(200,json={"returnStatus":{"code":"0400"},"CN":"123"}))) as client:
        with pytest.raises(courier.TCSError):
            courier.track(settings(),"ORDER1",client=client)


def test_timeout_does_not_retry_booking():
    calls=[]
    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("uncertain",request=request)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(courier.TCSUncertain):
            courier.book(settings(),{"id":"ORDER1","customer_name":"Buyer","customer_phone":"923001234567","delivery_address":"Street 1","payment_method":"COD","total_cents":12345},destination_city="Lahore",email="buyer@example.com",weight=1,pieces=1,client=client)
    assert len(calls)==1


from backend.tests.test_uc04_orders import owner_orders, product, draft
from backend.app.core.config import get_settings


def prepared(owner_orders,monkeypatch):
    client,db,headers,_=owner_orders
    for key,value in {"TCS_CLIENT_KEY":"test-client","TCS_USERNAME":"test-user","TCS_PASSWORD":"test-password","TCS_COST_CENTER_CODE":"C001","TCS_ORIGIN_CITY":"Karachi"}.items():
        monkeypatch.setenv(key,value)
    get_settings.cache_clear()
    item=product(client,headers)
    oid=draft(client,headers,item["id"]).json()["id"]
    result=client.post(f"/api/orders/{oid}/confirm",headers=headers)
    assert result.status_code==200,result.text
    return client,headers,oid


def test_owner_booking_replay_and_cancellation(owner_orders,monkeypatch):
    client,headers,oid=prepared(owner_orders,monkeypatch)
    calls=[]
    monkeypatch.setattr(courier,"book",lambda *a,**k:calls.append(oid) or "123456789")
    url=f"/api/orders/{oid}/tcs/book"
    payload={"destination_city":"Lahore","email":"buyer@example.com","weight":1,"pieces":1}
    assert client.post(url,json=payload).status_code==401
    response=client.post(url,headers=headers,json=payload)
    assert response.status_code==200,response.text
    assert response.json()["courier_shipment"]["consignment"]=="123456789"
    assert client.post(url,headers=headers,json=payload).status_code==409
    assert len(calls)==1
    assert client.post(f"/api/orders/{oid}/cancel",headers=headers).status_code==409
    monkeypatch.setattr(courier,"cancel",lambda *a,**k:{"returnStatus":{"code":"0200"}})
    assert client.post(f"/api/orders/{oid}/tcs/cancel",headers=headers).json()["courier_shipment"]["status"]=="CANCELLED"
    assert client.post(f"/api/orders/{oid}/cancel",headers=headers).status_code==200


def test_uncertain_booking_blocks_shipping_cancel_and_replay(owner_orders,monkeypatch):
    client,headers,oid=prepared(owner_orders,monkeypatch)
    def timeout(*a,**k): raise courier.TCSUncertain("Uncertain")
    monkeypatch.setattr(courier,"book",timeout)
    url=f"/api/orders/{oid}/tcs/book"
    payload={"destination_city":"Lahore","email":"buyer@example.com","weight":1,"pieces":1}
    assert client.post(url,headers=headers,json=payload).status_code==502
    assert client.get(f"/api/orders/{oid}",headers=headers).json()["courier_shipment"]["status"]=="UNCERTAIN"
    assert client.post(url,headers=headers,json=payload).status_code==409
    assert client.post(f"/api/orders/{oid}/cancel",headers=headers).status_code==409
    assert client.post(f"/api/orders/{oid}/ship",headers=headers).status_code==409

    monkeypatch.setattr(courier,"track",lambda *a,**k:{"cnDetail":[{"customerRefernceNumber":oid,"consignmentNumber":"987654321"}]})
    recovered=client.post(f"/api/orders/{oid}/tcs/reconcile",headers=headers)
    assert recovered.status_code==200,recovered.text
    assert recovered.json()["status"]=="CONFIRMED"
    assert recovered.json()["courier_shipment"]["consignment"]=="987654321"


def test_flat_cancellation_response_from_openapi():
    with httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(200,json={"code":"0200","status":"SUCCESS"}))) as client:
        assert courier.cancel(settings(),"123456789",client=client)["code"]=="0200"


def test_uncertain_cancellation_can_be_owner_resolved(owner_orders,monkeypatch):
    client,headers,oid=prepared(owner_orders,monkeypatch)
    monkeypatch.setattr(courier,"book",lambda *a,**k:"123456789")
    payload={"destination_city":"Lahore","email":"buyer@example.com","weight":1,"pieces":1}
    assert client.post(f"/api/orders/{oid}/tcs/book",headers=headers,json=payload).status_code==200
    def timeout(*a,**k): raise courier.TCSUncertain("Uncertain")
    monkeypatch.setattr(courier,"cancel",timeout)
    assert client.post(f"/api/orders/{oid}/tcs/cancel",headers=headers).status_code==502
    response=client.post(f"/api/orders/{oid}/tcs/resolve-cancellation",headers=headers,json={"outcome":"cancelled","evidence":"Confirmed cancelled in TCS merchant portal, support reference 123"})
    assert response.status_code==200,response.text
    assert response.json()["courier_shipment"]["status"]=="CANCELLED"
    assert client.post(f"/api/orders/{oid}/cancel",headers=headers).status_code==200
