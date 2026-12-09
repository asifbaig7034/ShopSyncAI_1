"""Registered customers recover only their own local storefront history."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from backend.app.core.config import get_settings
from backend.app.main import create_app


def _owner(client):
    result = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "ShopSync",
        "email": "customer-accounts-owner@example.com", "password": "owner-password-123",
    })
    assert result.status_code == 201, result.text
    return {"Authorization": "Bearer " + result.json()["access_token"]}


def _signup(client, name, email):
    response = client.post("/api/storefront/accounts/signup", json={
        "name": name, "email": email, "password": "strong-passphrase-123",
    })
    assert response.status_code == 201, response.text
    session = response.json()
    return {"Authorization": "Bearer " + session["access_token"]}, session


def test_customer_accounts_keep_owner_messages_and_order_requests_private(demo):
    client, db, _, _headers = demo
    owner = _owner(client)
    product_response = client.post("/api/products", headers=owner, json={
        "sku": "BAG-ACCOUNT", "name": "Canvas bag", "price_cents": 150000,
        "stock_qty": 3,
    })
    assert product_response.status_code == 201, product_response.text
    product = product_response.json()
    alice, info_alice = _signup(client, "Alice Buyer", "alice@example.com")
    bob, info_bob = _signup(client, "Bob Buyer", "bob@example.com")
    assert info_alice["customer_id"].startswith("shop-")
    assert info_alice["customer_id"] != info_bob["customer_id"]
    assert "password_hash" not in str(info_alice) and "password_hash" not in str(info_bob)
    assert client.get("/api/storefront/conversation", headers=alice).json() == {"conversation": None}
    assert client.get("/api/storefront/conversation", headers=bob).json() == {"conversation": None}

    sent = client.post("/api/storefront/messages", headers=alice, json={
        "text": "Please tell me about this bag", "external_id": "alice-bag-question",
    })
    assert sent.status_code == 200, sent.text
    alice_thread = sent.json()["conversation"]
    assert alice_thread["messages"][0]["text"] == "Please tell me about this bag"
    assert client.get("/api/storefront/conversation", headers=bob).json() == {"conversation": None}
    request = client.post("/api/storefront/order-requests", headers=bob, json={
        "items": [{"product_id": product["id"], "quantity": 1}],
        "external_id": "bob-bag-request-01",
    })
    assert request.status_code == 200, request.text
    bob_thread = request.json()["conversation"]
    assert bob_thread["id"] != alice_thread["id"]
    assert "Alice" not in str(bob_thread) and "alice-bag-question" not in str(bob_thread)
    assert client.get("/api/storefront/conversation", headers=alice).json()["conversation"] == alice_thread
    assert client.get("/api/orders", headers=owner).json() == []
    assert client.get("/api/products", headers=owner).json()[0]["stock_qty"] == 3
    assert client.get("/api/orders", headers=alice).status_code == 401
    assert client.get("/api/conversations", headers=bob).status_code == 401
    assert client.get("/api/storefront/accounts/me", headers=owner).status_code == 401

    owner_threads = client.get("/api/conversations", headers=owner).json()["items"]
    assert {row["customer_name"] for row in owner_threads} == {"Alice Buyer", "Bob Buyer"}
    answer = client.post(f"/api/conversations/{alice_thread['id']}/messages", headers=owner,
                         json={"text": "Yes, the canvas bag is available.",
                               "external_id": "owner-reply-alice-01"})
    assert answer.status_code == 200, answer.text
    assert len(client.get("/api/storefront/conversation", headers=alice).json()["conversation"]["messages"]) == 2
    assert len(client.get("/api/storefront/conversation", headers=bob).json()["conversation"]["messages"]) == 1
    stored = db.storefront_customers.find_one({"customer_id": info_alice["customer_id"]})
    assert stored is not None and stored.get("password_hash") != "strong-passphrase-123"
    assert info_alice["access_token"] not in str(stored)
    assert db.storefront_customer_sessions.find_one({
        "owner_id": stored["owner_id"], "account_id": stored["_id"],
    })["token_hash"] != info_alice["access_token"]


def test_customer_relogin_restores_history_and_logout_revokes_only_own_token(demo):
    client, db, _, _headers = demo
    owner = _owner(client)
    alice, info = _signup(client, "Alice", "ALICE@example.com")
    legacy = client.post("/api/storefront/sessions")
    assert legacy.status_code == 201, legacy.text
    guest = {"Authorization": "Bearer " + legacy.json()["access_token"]}
    assert client.post("/api/storefront/messages", headers=guest, json={
        "text": "An anonymous question", "external_id": "legacy-guest-question-01",
    }).status_code == 401
    anonymous = None
    first = client.post("/api/storefront/messages", headers=alice, json={
        "text": "My account question", "external_id": "account-question-001",
    }).json()["conversation"]
    assert first["id"]
    assert client.get("/api/storefront/conversation", headers=guest).json()["conversation"] == anonymous
    assert client.get("/api/storefront/conversation", headers=alice).json()["conversation"] == first

    assert client.post("/api/storefront/accounts/logout", headers=alice).status_code == 204
    assert client.get("/api/storefront/conversation", headers=alice).status_code == 401
    assert client.get("/api/storefront/accounts/me", headers=alice).status_code == 401
    assert client.get("/api/storefront/conversation", headers=guest).json()["conversation"] == anonymous
    login = client.post("/api/storefront/accounts/login", json={
        "email": "alice@example.com", "password": "strong-passphrase-123",
    })
    assert login.status_code == 200, login.text
    assert login.json()["customer_id"] == info["customer_id"]
    current = {"Authorization": "Bearer " + login.json()["access_token"]}
    assert current != alice
    assert client.get("/api/storefront/conversation", headers=current).json()["conversation"] == first
    assert client.get("/api/storefront/accounts/me", headers=current).json()["email"] == "alice@example.com"
    # A fresh application instance against the same Mongo database retains it.
    with TestClient(create_app(db)) as new_client:
        relogin = new_client.post("/api/storefront/accounts/login", json={
            "email": "alice@example.com", "password": "strong-passphrase-123",
        })
        assert relogin.status_code == 200, relogin.text
        restored = {"Authorization": "Bearer " + relogin.json()["access_token"]}
        assert new_client.get("/api/storefront/conversation", headers=restored).json()["conversation"] == first
    assert client.get("/api/orders", headers=owner).json() == []


def test_customer_login_throttle_expiry_and_erasure(demo):
    client, db, _, _headers = demo
    owner = _owner(client)
    alice, info = _signup(client, "Alice", "alice@example.com")
    assert client.post("/api/storefront/accounts/signup", json={
        "name": "Another Alice", "email": "ALICE@example.com",
        "password": "strong-passphrase-123",
    }).status_code == 409
    for _ in range(5):
        failed = client.post("/api/storefront/accounts/login", json={
            "email": "alice@example.com", "password": "wrong-password",
        })
        assert failed.status_code == 401
    locked = client.post("/api/storefront/accounts/login", json={
        "email": "alice@example.com", "password": "strong-passphrase-123",
    })
    assert locked.status_code == 429
    bad_unknown = client.post("/api/storefront/accounts/login", json={
        "email": "nobody@example.com", "password": "wrong-password",
    })
    assert bad_unknown.status_code == 401 and bad_unknown.json()["detail"] == failed.json()["detail"]

    initial = client.post("/api/storefront/messages", headers=alice, json={
        "text": "Please help", "external_id": "message-before-erasure",
    })
    assert initial.status_code == 200, initial.text
    cid = initial.json()["conversation"]["id"]
    assert client.post(f"/api/conversations/{cid}/erase", headers=owner,
                       json={"confirmation": "ERASE"}).status_code == 200
    assert client.get("/api/storefront/conversation", headers=alice).json() == {"conversation": None}
    assert client.post("/api/storefront/messages", headers=alice, json={
        "text": "Please help", "external_id": "message-before-erasure",
    }).status_code == 409
    recovered = client.post("/api/storefront/messages", headers=alice, json={
        "text": "New question", "external_id": "message-after-erasure",
    })
    assert recovered.status_code == 200 and recovered.json()["conversation"]["id"] == cid
    session = db.storefront_customer_sessions.find_one({"account_id": db.storefront_customers.find_one({
        "customer_id": info["customer_id"],
    })["_id"]})
    db.storefront_customer_sessions.update_one({"_id": session["_id"]}, {
        "$set": {"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)},
    })
    assert client.get("/api/storefront/conversation", headers=alice).status_code == 401
    assert client.post("/api/storefront/messages", headers=alice, json={
        "text": "expired", "external_id": "after-expiry-001",
    }).status_code == 401


def test_customer_account_signup_needs_durable_mongo_not_disposable_fallback(demo, monkeypatch):
    monkeypatch.setenv("MONGODB_URI", "")
    get_settings.cache_clear()
    # The fixture's injected disposable DB exercises the account flow. A
    # normally constructed app must not promise returning history in memory.
    client = TestClient(create_app())
    signup = client.post("/api/storefront/accounts/signup", json={
        "name": "Alice", "email": "alice@example.com", "password": "strong-passphrase-123",
    })
    assert signup.status_code == 503 and "MONGODB_URI" in signup.text
    login = client.post("/api/storefront/accounts/login", json={
        "email": "alice@example.com", "password": "strong-passphrase-123",
    })
    assert login.status_code == 503 and "MONGODB_URI" in login.text


def test_customer_password_recovery_preserves_account_and_revokes_old_session(demo,monkeypatch):
    from backend.app.application.services import storefront_accounts as accounts
    client,db,_,_=demo
    _owner(client)
    headers,info=_signup(client,'Recovery Buyer','recover-buyer@example.com')
    monkeypatch.setenv('SMTP_HOST','127.0.0.1');get_settings.cache_clear()
    sent=[]
    monkeypatch.setattr(accounts,'send_customer_password_reset_email',lambda settings,email,code:sent.append((email,code)),raising=False)
    requested=client.post('/api/storefront/accounts/password-reset/request',json={'email':'RECOVER-BUYER@example.com'})
    unknown=client.post('/api/storefront/accounts/password-reset/request',json={'email':'missing@example.com'})
    assert requested.status_code==200 and requested.json()==unknown.json()
    assert len(sent)==1 and sent[0][1] not in requested.text
    account=db.storefront_customers.find_one({'email':'recover-buyer@example.com'})
    assert sent[0][1] not in str(account)
    payload={'email':'recover-buyer@example.com','code':sent[0][1],'password':'new-customer-password-123'}
    assert client.post('/api/storefront/accounts/password-reset/confirm',json=payload).status_code==200
    assert client.post('/api/storefront/accounts/password-reset/confirm',json=payload).status_code==400
    assert client.get('/api/storefront/accounts/me',headers=headers).status_code==401
    assert client.post('/api/storefront/accounts/login',json={'email':payload['email'],'password':'strong-passphrase-123'}).status_code==401
    signed=client.post('/api/storefront/accounts/login',json={'email':payload['email'],'password':payload['password']})
    assert signed.status_code==200 and signed.json()['customer_id']==info['customer_id']


def test_customer_reset_rejects_expired_code_and_missing_mail_configuration(demo,monkeypatch):
    from backend.app.application.services import storefront_accounts as accounts
    client,db,_,_=demo
    _owner(client);_signup(client,'Expiry Buyer','expired-buyer@example.com')
    monkeypatch.setenv('SMTP_HOST','');get_settings.cache_clear()
    url='/api/storefront/accounts/password-reset/request'
    assert client.post(url,json={'email':'expired-buyer@example.com'}).status_code==503
    monkeypatch.setenv('SMTP_HOST','127.0.0.1');get_settings.cache_clear()
    sent=[];monkeypatch.setattr(accounts,'send_customer_password_reset_email',lambda settings,email,code:sent.append(code),raising=False)
    assert client.post(url,json={'email':'expired-buyer@example.com'}).status_code==200
    assert client.post(url,json={'email':'expired-buyer@example.com'}).status_code==200
    assert len(sent)==1
    db.storefront_customers.update_one({'email':'expired-buyer@example.com'},{'$set':{'password_reset.expires_at':datetime.now(timezone.utc)-timedelta(seconds=1)}})
    assert client.post('/api/storefront/accounts/password-reset/confirm',json={'email':'expired-buyer@example.com','code':sent[0],'password':'new-customer-password-123'}).status_code==400


def test_reset_delivery_failure_removes_code_and_sessions_reject_after_cleanup_failure(demo,monkeypatch):
    from backend.app.application.services import storefront_accounts as accounts
    client,db,_,_=demo
    owner_headers=_owner(client)
    old_headers,_=_signup(client,'Session Buyer','session-buyer@example.com')
    owner=db.owners.find_one({'role':'owner','demo':False})
    account_id,email,code=accounts.prepare_password_reset(db,owner,'session-buyer@example.com')
    def failed_delivery(*args):raise RuntimeError('test mail unavailable')
    monkeypatch.setattr(accounts,'send_customer_password_reset_email',failed_delivery)
    accounts.deliver_password_reset(db,get_settings(),account_id,email,code)
    assert 'password_reset' not in db.storefront_customers.find_one({'_id':account_id})
    db.storefront_customers.update_one({'_id':account_id},{'$unset':{'password_reset_requested_at':''}})
    _,_,code=accounts.prepare_password_reset(db,owner,email)
    def failed_cleanup(*args,**kwargs):raise RuntimeError('test cleanup unavailable')
    monkeypatch.setattr(db.storefront_customer_sessions,'delete_many',failed_cleanup)
    assert accounts.confirm_password_reset(db,owner,email,code,'new-session-password-123')
    assert client.get('/api/storefront/accounts/me',headers=old_headers).status_code==401
    assert client.get('/api/account/me',headers=owner_headers).status_code==200


def test_customer_recovery_requests_are_rate_limited(demo,monkeypatch):
    client,db,_,_=demo
    _owner(client)
    monkeypatch.setenv('SMTP_HOST','127.0.0.1');get_settings.cache_clear()
    url='/api/storefront/accounts/password-reset/request'
    for _ in range(5):assert client.post(url,json={'email':'unregistered@example.com'}).status_code==200
    assert client.post(url,json={'email':'unregistered@example.com'}).status_code==429
