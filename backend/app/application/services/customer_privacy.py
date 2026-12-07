"""Owner-requested deletion of UC-3 customer data in the local ShopSync store.

The bounded tombstone keeps only opaque inbound IDs for a short period so
Meta's retry of an already-erased event cannot recreate the conversation.
It does not retain the phone, message bodies or order details. UC-4 accounting
records and messages already delivered through Meta are intentionally outside
this local erasure operation.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from pymongo.errors import DuplicateKeyError

from . import customer_service, owner_chat_customer_actions
from ..events.event_types import CUSTOMER_COMPLAINT


class CustomerDataNotFound(Exception):
    """The target is not an owner-scoped customer conversation."""


class CustomerDataBusy(Exception):
    """Deleting now could race with an outbound message or hide its outcome."""


_DONE = frozenset({"accepted", "sent", "delivered", "read", "failed", "expired", "uncertain"})
_TOMBSTONE_RETENTION = timedelta(days=14)


def erase_customer_data(db, owner: dict, conversation_id: str, *,
                        acknowledge_uncertain_delivery: bool = False) -> dict:
    """Delete one owner's UC-3 thread and related records; never touch UC-4.

    Our prototype runs exactly one API worker. The shared conversation lock
    serializes this request with inbound messages in that process. The durable
    erasing marker also blocks late webhook events and send jobs while the
    MongoDB collections are removed. After completion only known old inbound
    IDs are rejected; a genuinely new customer message can begin a new thread.
    """
    if not isinstance(conversation_id, str) or not re.fullmatch(r"[a-f0-9]{32}", conversation_id):
        raise CustomerDataNotFound("Customer conversation not found")
    owner_id = str(owner["_id"])
    if owner.get("role") != "owner" or owner.get("demo") is not False:
        raise CustomerDataNotFound("Customer conversation not found")
    with customer_service._lock_for(conversation_id):
        query = {"_id": conversation_id, "owner_id": owner_id}
        doc = db.conversations.find_one(query)
        marker = db.customer_erasure_tombstones.find_one(query)
        if doc is None:
            # A crash after deleting the conversation but before completing
            # the marker can be recovered without reviving the deleted data.
            if marker and marker.get("status") == "erasing":
                owner_chat_customer_actions.erase_owner_chat_customer_copies(
                    db, owner_id, conversation_id,
                )
                db.customer_erasure_tombstones.update_one(query, {"$set": {"status": "complete"}})
                return {"erased": True, "conversation_id": conversation_id}
            if marker and marker.get("status") == "complete":
                owner_chat_customer_actions.erase_owner_chat_customer_copies(
                    db, owner_id, conversation_id,
                )
                return {"erased": True, "conversation_id": conversation_id}
            raise CustomerDataNotFound("Customer conversation not found")

        if doc.get("channel") == "whatsapp":
            jobs = list(db.whatsapp_outbox.find({"owner_id": owner_id,
                                                  "conversation_id": conversation_id},
                                                 {"status": 1, "provider_message_id": 1,
                                                  "phone_number_id": 1}))
            # A queued message also lives inside the conversation before an
            # outbox job has been repaired; consider both durable sources.
            if (any(message.get("delivery_status") == "queued"
                    for message in doc.get("messages", []))
                    or any(job.get("status") not in _DONE for job in jobs)):
                raise CustomerDataBusy("WhatsApp reply queued or sending; wait for it to finish before erasing.")
            if (not acknowledge_uncertain_delivery
                    and (any(message.get("delivery_status") == "uncertain"
                             for message in doc.get("messages", []))
                         or any(job.get("status") == "uncertain" for job in jobs))):
                raise CustomerDataBusy(
                    "A WhatsApp reply has uncertain delivery. Review it, then explicitly "
                    "acknowledge uncertain delivery before erasing local data."
                )
        else:
            jobs = []

        inbound_ids = {message.get("id") for message in doc.get("messages", [])
                       if message.get("role") == "customer" and isinstance(message.get("id"), str)}
        old_ids = marker.get("erased_inbound_ids", []) if marker else []
        inbound_ids.update(old_ids)
        # A customer thread is capped at 500 messages. Even across repeated
        # erasures we bound the replay memory to avoid unbounded Mongo rows.
        if len(inbound_ids) > 10_000:
            raise CustomerDataBusy("Too many previous message IDs to erase safely; owner review required.")
        now = datetime.now(timezone.utc)
        try:
            db.customer_erasure_tombstones.update_one(
                query,
                {"$set": {"status": "erasing", "erased_inbound_ids": sorted(inbound_ids),
                          "expires_at": now + _TOMBSTONE_RETENTION}},
                upsert=True,
            )
        except DuplicateKeyError as exc:
            raise CustomerDataBusy("Customer conversation erasure is already in progress.") from exc

        # Owner chat may have shown exact customer text, cached a response for
        # retry, or used the CID in a saved chat title. Erase those copies
        # before deleting the original thread so a restart can finish safely.
        owner_chat_customer_actions.erase_owner_chat_customer_copies(
            db, owner_id, conversation_id,
        )
        # Remove only customer-inbox artifacts. Complaint events carry no raw
        # phone, but their conversation IDs still link back to this customer.
        db.system_events.delete_many({"owner_id": owner_id, "event_type": CUSTOMER_COMPLAINT,
                                      "details.conversation_id": conversation_id})
        db.customer_complaints.delete_many({"owner_id": owner_id,
                                            "conversation_id": conversation_id})
        if jobs:
            for job in jobs:
                provider_id = job.get("provider_message_id")
                if isinstance(provider_id, str) and provider_id:
                    db.whatsapp_receipts.delete_many({
                        "owner_id": owner_id, "phone_number_id": job.get("phone_number_id"),
                        "provider_message_id": provider_id,
                    })
        db.whatsapp_outbox.delete_many({"owner_id": owner_id,
                                        "conversation_id": conversation_id})
        db.customer_profiles.delete_many({"owner_id": owner_id,
                                          "conversation_id": conversation_id})
        if doc.get("channel") == "storefront" and str(doc.get("customer_id", "")).startswith("shop-"):
            # A registered customer's product comments are public; removing
            # that customer's stored storefront data must withdraw them too.
            db.storefront_product_reviews.delete_many({
                "owner_id": owner_id, "customer_id": doc["customer_id"],
            })
        db.conversations.delete_one(query)
        db.customer_erasure_tombstones.update_one(query, {"$set": {"status": "complete"}})
        return {"erased": True, "conversation_id": conversation_id}
