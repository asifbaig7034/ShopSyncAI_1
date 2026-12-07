"""Offline UC-3 acceptance probes; no Meta account, token, or live customer data.

These cases are independently phrased fictional requests, not copies of the
implementation's regular expressions. A pass demonstrates the local simulator
and per-customer isolation, never end-to-end WhatsApp delivery or latency.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from backend.app.application.services import customer_service


# Each row is (language, expected customer intent/handling, fictional message).
# The observations are taken from the public simulator response and complaint
# records, without calling the classifier or relying on its internal regexes.
CASES = (
    ("en", "greeting", "Hi!"),
    ("en", "product", "Can you tell me the price of Cotton Shirt?"),
    ("en", "product", "Do you have Canvas Bag available?"),
    ("en", "recommendation", "Suggest something for a present"),
    ("en", "delivery", "Do you offer shipping options?"),
    ("en", "tracking", "Where has my package gone?"),
    ("en", "complaint_product", "The item I got is broken"),
    ("en", "complaint_delivery", "The delivery package is missing"),
    ("en", "human", "Can a manager respond?"),
    ("en", "unknown", "Can I book an appointment for alterations?"),
    ("roman_ur", "greeting", "assalam"),
    ("roman_ur", "product", "Cotton Shirt ka rate bata dein"),
    ("roman_ur", "product", "Canvas Bag price kitna hai?"),
    ("roman_ur", "recommendation", "mujhe koi product suggest kar dein"),
    ("roman_ur", "delivery", "shipping ki options bata dein"),
    ("roman_ur", "tracking", "mera parcel kidhar hai?"),
    ("roman_ur", "complaint_product", "galat size bheja hai"),
    ("roman_ur", "complaint_delivery", "parcel abhi bhi nahi aya"),
    ("roman_ur", "human", "owner se baat karao"),
    ("roman_ur", "unknown", "kya fitting appointment mil sakti hai?"),
    ("ur", "greeting", "سلام"),
    ("ur", "product", "Cotton Shirt کی قیمت بتائیں"),
    ("ur", "product", "Canvas Bag اسٹاک میں ہے؟"),
    ("ur", "recommendation", "کوئی اور مصنوعات تجویز کریں"),
    ("ur", "delivery", "ترسیل کے کیا اختیارات ہیں؟"),
    ("ur", "tracking", "میری ڈیلیوری کہاں پہنچی؟"),
    ("ur", "complaint_product", "غلط سامان ملا ہے"),
    ("ur", "complaint_delivery", "پارسل بہت دیر سے آیا"),
    ("ur", "human", "مالک سے رابطہ کرنا ہے"),
    ("ur", "unknown", "کیا آپ سلائی کا کام کرتے ہیں؟"),
)


def _owner(client, db):
    email = "uc3-acceptance-owner@example.com"
    response = client.post("/api/account/signup", json={
        "name": "Local Test Owner", "business_name": "Fictional Shop",
        "email": email, "password": "local-example-password-123",
    })
    assert response.status_code == 201, response.text
    return ({"Authorization": "Bearer " + response.json()["access_token"]},
            db.owners.find_one({"email": email}))


def _observed_kind(db, thread):
    complaint = db.customer_complaints.find_one({"conversation_id": thread["id"]})
    if complaint:
        return ("complaint_delivery" if complaint["category"] == "delivery"
                else "complaint_product")
    if thread["mode"] == "human":
        reason = thread.get("handover_reason") or ""
        if "requested the owner" in reason:
            return "human"
        if "Delivery status" in reason:
            return "tracking"
        return "unknown"
    answer = thread["messages"][-1]["text"]
    if answer.startswith(("Hello!", "Assalam o alaikum!", "السلام علیکم!")):
        return "greeting"
    if "Lahore: 3 days, PKR 250" in answer:
        return "delivery"
    if answer.startswith(("Currently available products:",
                          "Filhal available products:", "فی الحال دستیاب مصنوعات:")):
        return "recommendation"
    if "PKR 1,200.00" in answer and ("Cotton Shirt" in answer or "Canvas Bag" in answer):
        return "product"
    return "unknown"


def test_local_intent_and_language_acceptance_on_fictional_prompts(demo):
    client, db, _sample, _demo_headers = demo
    headers, owner = _owner(client, db)
    for sku, name in (("COTTON", "Cotton Shirt"), ("CANVAS", "Canvas Bag")):
        saved = client.post("/api/products", headers=headers, json={
            "sku": sku, "name": name, "price_cents": 120000, "stock_qty": 4,
        })
        assert saved.status_code == 201, saved.text
    configured = client.patch("/api/account/settings", headers=headers, json={
        "business_profile": {"delivery_options": "Lahore: 3 days, PKR 250"},
    })
    assert configured.status_code == 200, configured.text

    correct, failures = 0, []
    for index, (language, expected, message) in enumerate(CASES):
        response = client.post("/api/demo/messages", headers=headers, json={
            "customer_id": f"923001234{index:03d}",
            "external_id": f"offline-{index}", "text": message,
        })
        assert response.status_code == 200, response.text
        thread = response.json()["conversation"]
        observed = _observed_kind(db, thread)
        if (observed, thread["language"]) == (expected, language):
            correct += 1
        else:
            failures.append(f"{index}: expected {expected}/{language}, got "
                            f"{observed}/{thread['language']} for {message!r}")
    score = correct / len(CASES)
    print(f"UC-3 offline intent and language: {correct}/{len(CASES)} ({score:.1%})")
    assert score >= 0.85, f"Offline intent + language: {correct}/{len(CASES)} ({score:.1%}). " + "; ".join(failures)
    assert db.conversations.count_documents({"owner_id": str(owner["_id"])}) == len(CASES)


def test_fifty_simultaneous_fictional_customers_remain_isolated(demo):
    client, db, _sample, _demo_headers = demo
    _headers, owner = _owner(client, db)
    waiting = Barrier(50, timeout=30)

    def greeting(index):
        # A simultaneous local service-layer probe: not an HTTP load/latency
        # measurement and not 50 real WhatsApp sends.
        waiting.wait()
        return customer_service.receive_demo_message(
            db, owner, f"923009900{index:03d}", "Hello", f"simultaneous-{index}",
        )

    with ThreadPoolExecutor(max_workers=50) as executor:
        futures = [executor.submit(greeting, i) for i in range(50)]
        results = [future.result(timeout=40) for future in futures]
    ids = {thread["id"] for thread in results}
    profile_ids = {thread["customer_profile_id"] for thread in results}
    assert len(ids) == len(profile_ids) == 50
    assert all([message["role"] for message in thread["messages"]]
               == ["customer", "assistant"] for thread in results)
    owner_id = str(owner["_id"])
    saved_ids = {doc["_id"] for doc in db.conversations.find(
        {"owner_id": owner_id}, {"_id": 1},
    )}
    saved_profile_ids = {doc["_id"] for doc in db.customer_profiles.find(
        {"owner_id": owner_id}, {"_id": 1},
    )}
    assert saved_ids == ids, f"Lost {len(ids - saved_ids)} concurrent conversations"
    assert saved_profile_ids == profile_ids, (
        f"Lost {len(profile_ids - saved_profile_ids)} concurrent customer profiles"
    )
    assert db.conversations.count_documents({"owner_id": str(owner["_id"])}) == 50
    assert db.customer_profiles.count_documents({"owner_id": str(owner["_id"])}) == 50
    print("UC-3 offline concurrency: 50 distinct conversations and profiles isolated")
