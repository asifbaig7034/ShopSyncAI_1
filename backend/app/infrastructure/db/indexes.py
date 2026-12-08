"""Indexes for owner chat history, pending approvals, and event deduplication."""

from __future__ import annotations

from typing import Any


def ensure_indexes(db: Any) -> None:
    db.owners.create_index("email", unique=True)
    db.owners.create_index("singleton_key", unique=True, sparse=True)
    db.owner_sessions.create_index("token_hash", unique=True)
    db.owner_sessions.create_index("expires_at", expireAfterSeconds=0)
    db.login_attempts.create_index("expires_at", expireAfterSeconds=0)
    db.staff_users.create_index("email", unique=True)
    db.staff_users.create_index("owner_id")
    db.staff_sessions.create_index("expires_at", expireAfterSeconds=0)
    db.staff_invites.create_index("expires_at", expireAfterSeconds=0)
    db.staff_login_attempts.create_index("expires_at", expireAfterSeconds=0)
    # A Whapi channel and sender number can belong to only one business owner.
    # Sparse indexes leave existing Meta connections without these fields intact.
    db.integration_connections.create_index("whapi_channel_id", unique=True, sparse=True)
    db.integration_connections.create_index("whapi_phone_number", unique=True, sparse=True)
    db.integration_connections.create_index([("owner_id", 1), ("channel", 1)], unique=True)
    # Owner inbox reads conversations in recency order. Initialize these two
    # collections before concurrent customer messages can create either one.
    db.conversations.create_index([("owner_id", 1), ("updated_at", -1)])
    db.customer_profiles.create_index([("owner_id", 1), ("conversation_id", 1)])
    db.agent_runs.create_index([("owner_id", 1), ("conversation_id", 1), ("created_at", 1)])
    db.agent_runs.create_index("graph_run_id", unique=True, sparse=True)
    # The conversation ID itself is stored in MongoDB's already-unique _id.
    db.owner_chat_sessions.create_index("owner_id")
    # Retry receipts have only a hash of owner text, and expire independently
    # of the actual authenticated owner chat history.
    db.owner_chat_requests.create_index("created_at", expireAfterSeconds=7 * 24 * 60 * 60)
    db.owner_chat_sessions.create_index([("owner_id", 1), ("updated_at", -1), ("_id", -1)])
    db.owner_graph_runs.create_index([("owner_id", 1), ("conversation_id", 1), ("created_at", -1)])
    db.system_events.create_index("event_id", unique=True, sparse=True)
    # Older UC-2 audit events have no event_id. Check them by run before an
    # interrupted checkpoint replay adds a deterministic audit event.
    db.system_events.create_index([("owner_id", 1), ("event_type", 1), ("details.run_id", 1)])
    db.approval_requests.create_index([("owner_id", 1), ("status", 1)])
    db.approval_requests.create_index("request_key", unique=True, sparse=True)
    # A deterministic outgoing message ID already has MongoDB's unique _id.
    # The delivery worker scans only messages whose next attempt is due.
    db.whatsapp_outbox.create_index([("status", 1), ("next_attempt_at", 1)])
    # Keep early/out-of-order Meta receipts long enough to reconcile retries,
    # then discard them; unknown provider IDs must not accumulate forever.
    db.whatsapp_receipts.create_index("created_at", expireAfterSeconds=14 * 24 * 60 * 60)
    db.customer_assistant_events.create_index([("owner_id", 1), ("created_at", -1)])
    db.customer_complaints.create_index([("owner_id", 1), ("created_at", -1)])
    # Hash-only markers prevent deleted provider events from restoring chats.
    # Expiration bounds retention; new message IDs work immediately.
    db.customer_erasure_tombstones.create_index("expires_at", expireAfterSeconds=0)
    # Website order prompts are keyed by opaque request ID; due/pending
    # confirmations must not require scanning unrelated customer sessions.
    db.storefront_order_prompts.create_index([("status", 1), ("created_at", 1)])
    db.storefront_order_prompts.create_index("provider_message_id", unique=True, sparse=True)
    db.storefront_order_prompts.create_index("request_key", unique=True, sparse=True)
    db.storefront_sessions.create_index("token_hash", unique=True)
    db.storefront_sessions.create_index("expires_at", expireAfterSeconds=0)
    db.storefront_customers.create_index([("owner_id", 1), ("email", 1)], unique=True)
    db.storefront_customers.create_index("customer_id", unique=True)
    db.storefront_customer_sessions.create_index("token_hash", unique=True)
    db.storefront_customer_sessions.create_index("expires_at", expireAfterSeconds=0)
    db.storefront_login_attempts.create_index("expires_at", expireAfterSeconds=0)
    db.storefront_product_reviews.create_index([("owner_id", 1), ("product_id", 1), ("customer_id", 1)], unique=True)
    db.storefront_product_reviews.create_index([("owner_id", 1), ("product_id", 1), ("updated_at", -1)])
