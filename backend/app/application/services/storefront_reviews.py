"""Owner-scoped public product reviews from signed-in storefront customers.

Only ratings and review text are published. Customer identity stays in MongoDB
to enforce one editable review per customer and product; it is never returned
in public responses.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from . import order_service, storefront_service


class ReviewProductUnavailable(Exception):
    """The requested product is not in this owner's active catalogue."""


def _product(db, product_id: str) -> tuple[str, str]:
    if not re.fullmatch(r"(?:[A-Fa-f0-9]{16}|[A-Fa-f0-9]{32})", product_id):
        raise ReviewProductUnavailable("Product not found")
    owner = storefront_service._owner(db)
    if owner is None:
        raise ReviewProductUnavailable("Product not found")
    try:
        products = order_service.list_products(owner)
    except Exception as exc:
        raise storefront_service.StorefrontUnavailable("Product catalogue is temporarily unavailable") from exc
    canonical = product_id.upper()
    if not any(row["id"] == canonical and row.get("active") == 1 for row in products):
        raise ReviewProductUnavailable("Product not found")
    return str(owner["_id"]), canonical


def _public(review: dict) -> dict:
    def stamp(value: datetime) -> str:
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()

    return {"id": str(review["_id"]), "stars": review["stars"],
            "comment": review["comment"], "created_at": stamp(review["created_at"]),
            "updated_at": stamp(review["updated_at"])}


def _summary(db, owner_id: str, product_id: str) -> dict:
    stats = list(db.storefront_product_reviews.aggregate([
        {"$match": {"owner_id": owner_id, "product_id": product_id}},
        {"$group": {"_id": None, "review_count": {"$sum": 1},
                    "average_rating": {"$avg": "$stars"}}},
    ]))
    # MongoDB returns no group for an empty match; mongomock may return a
    # synthetic zero-count group whose $avg is None. Both mean no reviews.
    if not stats or stats[0]["review_count"] == 0:
        return {"review_count": 0, "average_rating": 0.0}
    return {"review_count": stats[0]["review_count"],
            "average_rating": round(stats[0]["average_rating"], 1)}


def catalog_ratings(db, owner_id: str, product_ids: list[str]) -> dict[str, dict]:
    """Aggregate all catalogue ratings in one MongoDB query."""
    if not product_ids:
        return {}
    return {row["_id"]: {"review_count": row["review_count"],
                         "average_rating": round(row["average_rating"], 1)}
            for row in db.storefront_product_reviews.aggregate([
                {"$match": {"owner_id": owner_id, "product_id": {"$in": product_ids}}},
                {"$group": {"_id": "$product_id", "review_count": {"$sum": 1},
                            "average_rating": {"$avg": "$stars"}}},
            ])}


def public_reviews(db, product_id: str, account: dict | None = None,
                   *, limit: int = 20, offset: int = 0) -> dict:
    owner_id, canonical = _product(db, product_id)
    reviews = db.storefront_product_reviews.find({
        "owner_id": owner_id, "product_id": canonical,
    }).sort([("updated_at", -1), ("_id", -1)]).skip(offset).limit(limit)
    page = [_public(row) for row in reviews]
    summary = _summary(db, owner_id, canonical)
    mine = None
    if account and account.get("owner_id") == owner_id and account.get("session_type") == "customer_account":
        doc = db.storefront_product_reviews.find_one({
            "owner_id": owner_id, "product_id": canonical,
            "customer_id": account["customer_id"],
        })
        mine = _public(doc) if doc else None
    return {"reviews": page, "my_review": mine, "has_more": offset + len(page) < summary["review_count"],
            "limit": limit, "offset": offset, **summary}


def save_review(db, account: dict, product_id: str, stars: int, comment: str) -> dict:
    owner_id, canonical = _product(db, product_id)
    if account.get("owner_id") != owner_id or account.get("session_type") != "customer_account":
        raise ReviewProductUnavailable("Product not found")
    key = {"owner_id": owner_id, "product_id": canonical,
           "customer_id": account["customer_id"]}
    now = datetime.now(timezone.utc)
    collection = db.storefront_product_reviews
    changes = {"$set": {"stars": stars, "comment": comment, "updated_at": now},
               "$setOnInsert": {"created_at": now}}
    try:
        saved = collection.find_one_and_update(
            key, changes, upsert=True, return_document=ReturnDocument.AFTER,
        )
    except DuplicateKeyError:
        # Two concurrent submissions may compete to create the same review.
        # The unique index chooses one; update only this account's own record.
        saved = collection.find_one_and_update(
            key, {"$set": changes["$set"]}, return_document=ReturnDocument.AFTER,
        )
    return {"review": _public(saved), **_summary(db, owner_id, canonical)}


def delete_review(db, account: dict, product_id: str) -> dict:
    owner_id, canonical = _product(db, product_id)
    if account.get("owner_id") != owner_id or account.get("session_type") != "customer_account":
        raise ReviewProductUnavailable("Product not found")
    result = db.storefront_product_reviews.delete_one({
        "owner_id": owner_id, "product_id": canonical,
        "customer_id": account["customer_id"],
    })
    return {"deleted": bool(result.deleted_count), **_summary(db, owner_id, canonical)}
