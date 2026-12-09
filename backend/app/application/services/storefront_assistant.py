"""Private customer-assistant messages from authenticated storefront accounts.

Only the account session, never a supplied phone or email, selects a thread.
Automatic answers use the owner's saved catalogue and policies. Complaints,
explicit requests for a person, and questions without a grounded answer pause
the assistant for owner review; the owner still sees the verbatim customer text.
"""

from __future__ import annotations

import hashlib
import json

from bson import ObjectId

from . import complaint_service, customer_service as chat, storefront_service as shop


class AssistantUnavailable(Exception):
    pass


_ACK = {
    "en": "Owner review needed. I have sent your message to the owner.",
    "roman_ur": "Owner ki approval chahiye. Ap ka message owner ko bhej diya hai.",
    "ur": "مالک کی منظوری درکار ہے۔ آپ کا پیغام مالک کو بھیج دیا گیا ہے۔",
}


def _public(db, account: dict) -> dict:
    thread = shop.public_thread(db, account)
    if thread is None:
        raise chat.ConversationNotFound("Conversation not found")
    return {"conversation": thread, "needs_owner_review": thread["mode"] == "human"}


def _complete(db, account: dict, cid: str, inbound_id: str, reply_id: str) -> dict:
    # Activity carries no query body, contact details, or message text. The
    # owner can inspect the exact customer question in their scoped inbox.
    doc = db.conversations.find_one({"_id": cid, "owner_id": account["owner_id"]})
    if doc is None:
        raise chat.ConversationNotFound("Conversation not found")
    reply = next((row for row in doc["messages"] if row["id"] == reply_id), None)
    outcome = "answered" if reply and reply.get("role") == "assistant" else "owner_review"
    if reply or doc["mode"] == "human":
        db.customer_assistant_events.update_one(
            {"_id": f"uc3:assistant:{inbound_id}"}, {"$setOnInsert": {
                "owner_id": account["owner_id"], "conversation_id": cid,
                "outcome": outcome, "created_at": chat._now(),
            }}, upsert=True,
        )
    return _public(db, account)


def send(db, account: dict, text: str, external_id: str, *, kind: str) -> dict:
    """Save a query once, respond with facts, or pause once for its owner.

    The durable inbound ID is tied to this authenticated account and request
    kind. Replays with the same ID and identical payload do not append answers
    or duplicate a complaint. A changed payload with the same ID is rejected.
    """
    if account.get("session_type") != "customer_account" or kind not in ("query", "complaint"):
        raise AssistantUnavailable("Customer sign-in is required to ask the assistant")
    owner_id, customer_id = account["owner_id"], account["customer_id"]
    if not ObjectId.is_valid(owner_id):
        raise AssistantUnavailable("Customer account is unavailable")
    owner = db.owners.find_one({"_id": ObjectId(owner_id), "role": "owner", "demo": False})
    if owner is None:
        raise AssistantUnavailable("Customer account is unavailable")
    cid = chat._id(owner_id, customer_id, "storefront")
    inbound_id = chat._message_id(cid, external_id, "customer")
    reply_id = "out-" + inbound_id.removeprefix("customer-")
    clean = text.strip()
    digest = hashlib.sha256(json.dumps(["assistant", kind, clean], ensure_ascii=False,
                                   separators=(",", ":")).encode("utf-8")).hexdigest()
    with chat._lock_for(cid):
        chat._check_erased_inbound(db, owner_id, cid, inbound_id)
        chat._ensure_conversation(db, owner, customer_id, channel="storefront")
        doc = db.conversations.find_one({"_id": cid, "owner_id": owner_id,
                                         "customer_id": customer_id, "channel": "storefront"})
        if doc is None:
            raise chat.ConversationConflict("Customer conversation unavailable")
        existing = next((item for item in doc["messages"] if item["id"] == inbound_id), None)
        if existing and existing.get("storefront_request_hash") != digest:
            raise chat.ConversationConflict("This message ID belongs to a different request")
        # Old provider outages accidentally paused the entire conversation.
        # Resume only that automatic pause, never a complaint or owner takeover.
        last_result = doc.get('agent_memory', {}).get('last_result', {})
        failed_id = doc.get('agent_memory', {}).get('last_inbound')
        failed_index = next((i for i, row in enumerate(doc['messages'])
                             if row.get('id') == failed_id), None)
        after_failure = doc['messages'][failed_index + 1:] if failed_index is not None else []
        if (not existing and doc['mode'] == 'human'
                and doc.get('handover_reason') == 'Customer agent needs owner assistance'
                and last_result.get('reason') in ('model_unavailable', 'deadline')
                and failed_index is not None
                and owner.get('agent_settings', {}).get('customer_commerce')
                and kind == 'query' and not chat.HUMAN_INTENT.search(clean)
                and not chat.COMPLAINT_INTENT.search(clean)
                and not any(row.get('role') == 'owner' or
                            (row.get('role') == 'customer' and
                             (chat.HUMAN_INTENT.search(row.get('text', '')) or
                              chat.COMPLAINT_INTENT.search(row.get('text', ''))))
                            for row in after_failure)
                and not db.storefront_order_prompts.find_one({
                    'owner_id': owner_id, 'customer_id': customer_id, 'status': 'risk_hold'})):
            db.conversations.update_one({
                '_id': cid, 'owner_id': owner_id, 'mode': 'human',
                'handover_reason': 'Customer agent needs owner assistance',
                'messages': {'$size': len(doc['messages'])},
            }, {'$set': {'mode': 'bot', 'handover_reason': None}})
            doc = db.conversations.find_one({'_id': cid, 'owner_id': owner_id})
        if (not existing and doc["mode"] == "human"
                and doc.get("handover_reason") != "Owner is reviewing this conversation"):
            # Earlier storefront requests all used owner handoff. Once the
            # owner answered the latest customer message, a *new* question can
            # return to the agent. An explicit owner takeover instead stays
            # paused until the owner explicitly resumes. Never resume an
            # unanswered handoff or a retry of the triggering message.
            last_customer = max((idx for idx, row in enumerate(doc["messages"])
                                 if row.get("role") == "customer"), default=-1)
            owner_after = next((idx for idx in range(len(doc["messages"]) - 1,
                                                     last_customer, -1)
                                if doc["messages"][idx].get("role") == "owner"), None)
            if last_customer >= 0 and owner_after is not None:
                # Protect against a newer inbound written by another worker.
                db.conversations.update_one({
                    "_id": cid, "owner_id": owner_id,
                    "customer_id": customer_id, "channel": "storefront", "mode": "human",
                    f"messages.{owner_after}.id": doc["messages"][owner_after]["id"],
                    f"messages.{len(doc['messages'])}": {"$exists": False},
                }, {"$set": {"mode": "bot", "handover_reason": None}})
        if not existing:
            message = chat._message(inbound_id, "customer", clean)
            message["storefront_request_hash"] = digest
            chat._append(db, owner_id, cid, message)
        db.conversations.update_one({"_id": cid, "owner_id": owner_id},
                                    {"$set": {"customer_name": account["customer_name"]}})
        doc = db.conversations.find_one({"_id": cid, "owner_id": owner_id})
        if existing and (doc["mode"] == "human" or any(
                item["id"] == reply_id for item in doc["messages"])):
            if kind == "complaint" or chat.COMPLAINT_INTENT.search(clean):
                complaint_service.flag_complaint(db, owner, cid, inbound_id, clean,
                                                 channel="storefront")
            return _complete(db, account, cid, inbound_id, reply_id)
        language = chat.language_of(clean)
        db.conversations.update_one({"_id": cid, "owner_id": owner_id},
                                    {"$set": {"language": language}})
        if kind == "complaint" or chat.COMPLAINT_INTENT.search(clean):
            if doc["mode"] == "bot":
                chat._handover(db, owner_id, cid,
                               "Needs owner approval: customer complaint", reply_id,
                               language, _ACK[language])
            complaint_service.flag_complaint(db, owner, cid, inbound_id, clean,
                                             channel="storefront")
            return _complete(db, account, cid, inbound_id, reply_id)
        if doc["mode"] == "human":
            return _complete(db, account, cid, inbound_id, reply_id)  # Handoff stays paused.
        if any(item["id"] == reply_id for item in doc["messages"]):
            return _complete(db, account, cid, inbound_id, reply_id)
        if not (owner.get("agent_settings") or {}).get("customer_commerce", False):
            chat._handover(db, owner_id, cid, "Needs owner approval: customer agent disabled",
                           reply_id, language, _ACK[language])
        elif chat.HUMAN_INTENT.search(clean):
            chat._handover(db, owner_id, cid, "Needs owner approval: customer requested a person",
                           reply_id, language, _ACK[language])
        elif (agent_result := chat._try_customer_agent(db,owner,doc,clean,inbound_id,language,session=account)) is not None:
            if (agent_result.get('reason') in ('model_unavailable', 'deadline')
                    and not agent_result.get('needs_owner_review')):
                chat._append(db,owner_id,cid,chat._message(reply_id,'assistant',agent_result['reply']),expected_mode='bot')
            elif agent_result['status']=='handover' or agent_result.get('needs_owner_review'):
                chat._handover(db,owner_id,cid,'Customer agent needs owner assistance',reply_id,language,agent_result['reply'])
            else:
                chat._append(db,owner_id,cid,chat._message(reply_id,'assistant',agent_result['reply']),expected_mode='bot')
        else:
            # The optional local model receives only approved generic vocabulary.
            # Prices, stock and answer text come solely from owner-scoped data.
            intent, language, model_status = chat._customer_hint(clean, language)
            db.conversations.update_one({"_id": cid, "owner_id": owner_id},
                                        {"$set": {"language": language,
                                                  "ai_mode": "groq" if model_status == "classified"
                                                             else "local_rules"}})
            if clean.casefold() in ("hello", "hi", "hey", "salam", "assalam o alaikum", "سلام", "السلام علیکم"):
                answer, reason = chat.TEXT["greeting"][language], ""
            else:
                answer, reason = chat._informational_reply(
                    owner, clean, language,
                    [item for item in doc["messages"] if item["id"] != inbound_id],
                    intent_hint=intent,
                )
            if answer is not None:
                chat._append(db, owner_id, cid, chat._message(reply_id, "assistant", answer),
                             expected_mode="bot")
            else:
                chat._handover(db, owner_id, cid,
                               "Needs owner approval: " + (reason or "Question needs a person"),
                               reply_id, language, _ACK[language])
        return _complete(db, account, cid, inbound_id, reply_id)
