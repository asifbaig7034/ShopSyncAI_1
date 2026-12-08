"""Customer & Commerce grounds price-range replies in current UC-4 products."""

from backend.app.application.services import customer_budget


def _send(client, headers, customer, content, external_id):
    response = client.post("/api/demo/messages", headers=headers, json={
        "customer_id": customer, "text": content, "external_id": external_id,
    })
    assert response.status_code == 200, response.text
    return response.json()["conversation"]


def test_agent_shows_only_in_stock_product_of_requested_kind_within_budget(demo):
    client, _db, _sample, _demo_headers = demo
    signup = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "Budget Shop",
        "email": "budget-owner@example.com", "password": "strong-owner-password-123",
    })
    assert signup.status_code == 201, signup.text
    headers = {"Authorization": "Bearer " + signup.json()["access_token"]}
    for sku, name, price, stock in (
        ("BAG-A", "Hand_Bag", 90000, 2),
        ("BAG-B", "Fancy Bag", 175000, 5),
        ("BAG-C", "Cheap Bag", 50000, 0),
        ("SHIRT-A", "Cotton Shirt", 65000, 8),
    ):
        created = client.post("/api/products", headers=headers, json={
            "sku": sku, "name": name, "price_cents": price, "stock_qty": stock,
        })
        assert created.status_code == 201, created.text

    for customer, query, label in (
        ("english", "Show me bags under PKR 1,000", "Price:"),
        ("roman", "Mera budget 1000 hai, bag dikhao", "Qeemat:"),
        ("urdu", "میرا بجٹ ۱۰۰۰ روپے ہے، بیگ دکھائیں", "قیمت:"),
    ):
        thread = _send(client, headers, customer, query, f"question-{customer}")
        assert thread["mode"] == "bot", thread
        reply = thread["messages"][-1]["text"]
        assert "Hand_Bag" in reply and "PKR 900.00" in reply
        assert label in reply
        assert all(name not in reply for name in ("Fancy Bag", "Cheap Bag", "Cotton Shirt"))

    no_matches = _send(client, headers, "english", "Show bags under 200", "under-budget")
    assert no_matches["mode"] == "bot"
    assert "No in-stock product" in no_matches["messages"][-1]["text"]
    assert "Fancy Bag" not in no_matches["messages"][-1]["text"]

    unknown_kind = _send(client, headers, "english", "Show shoes under PKR 1000",
                         "unknown-shoes")
    assert unknown_kind["mode"] == "bot"
    assert "No in-stock product" in unknown_kind["messages"][-1]["text"]
    assert all(name not in unknown_kind["messages"][-1]["text"]
               for name in ("Hand_Bag", "Fancy Bag", "Cotton Shirt"))

    no_preference = _send(client, headers, "english", "Show products under PKR 1000",
                          "without-category")
    assert "Hand_Bag" in no_preference["messages"][-1]["text"]
    assert "Cotton Shirt" in no_preference["messages"][-1]["text"]
    assert "Fancy Bag" not in no_preference["messages"][-1]["text"]


def test_budget_word_without_amount_prompts_customer_instead_of_owner():
    assert customer_budget.budget_cents("Please recommend something in my budget") is None
    assert customer_budget.has_budget_request("Please recommend something in my budget")
    assert customer_budget.budget_cents("2 bags under PKR 1,000") == 100000
    assert customer_budget.budget_cents("میرا بجٹ ۱۲۰۰ روپے ہے") == 120000
    assert customer_budget.budget_cents("Tell me the price of a bag") is None


def test_storefront_inbox_preview_keeps_exact_customer_question_after_agent_reply(demo):
    client, _db, _sample, _demo_headers = demo
    signup = client.post("/api/account/signup", json={
        "name": "Owner", "business_name": "Preview Shop",
        "email": "preview-owner@example.com", "password": "strong-owner-password-123",
    })
    assert signup.status_code == 201, signup.text
    headers = {"Authorization": "Bearer " + signup.json()["access_token"]}
    signup_customer = client.post("/api/storefront/accounts/signup", json={
        "name": "Budget Buyer", "email": "budget-buyer@example.com",
        "password": "customer-budget-pass-123",
    })
    assert signup_customer.status_code == 201, signup_customer.text
    customer = {"Authorization": "Bearer " + signup_customer.json()["access_token"]}
    query = "Need help choosing a bag under PKR 1000"
    posted = client.post("/api/storefront/assistant/messages", headers=customer,
                         json={"kind": "query", "text": query,
                               "external_id": "preview-budget-0001"})
    assert posted.status_code == 200 and posted.json()["needs_owner_review"] is False, posted.text
    preview = client.get("/api/conversations", headers=headers).json()["items"][0]
    assert preview["last_customer_query"]["text"] == query
    assert preview["pending_customer_queries"] == 0
