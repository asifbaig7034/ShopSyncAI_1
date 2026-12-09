import hashlib
import hmac
import json
import os
import re
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .agent_outbox import queue_agent_event
from . import db  # Preserve service.db for callers inspecting the shared ledger.
from .db import connect, database_path, transaction


class OrderError(Exception):
    def __init__(self, message, status=400):
        self.message, self.status = message, status
        super().__init__(message)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def uid():
    return uuid.uuid4().hex[:16].upper()


def product_uid():
    """Use the full random UUID for products without changing 16-digit order IDs."""
    return uuid.uuid4().hex.upper()


MEDIA_TYPES = {
    "image": {"image/jpeg": (".jpg", b"\xff\xd8\xff"),
              "image/png": (".png", b"\x89PNG\r\n\x1a\n"),
              "image/webp": (".webp", b"RIFF")},
    "video": {"video/mp4": (".mp4", b"ftyp"),
              "video/webm": (".webm", b"\x1a\x45\xdf\xa3")},
}
MEDIA_MAX_BYTES = {"image": 5 * 1024 * 1024, "video": 25 * 1024 * 1024}


def _media_dir() -> Path:
    return database_path().expanduser().resolve().parent / "product-media"


def _media_path(product_id: str, kind: str, filename: str) -> Path:
    if (not re.fullmatch(r"[A-Fa-f0-9]{16}|[A-Fa-f0-9]{32}", product_id)
            or kind not in MEDIA_TYPES
            or not re.fullmatch(r"[A-Fa-f0-9]{16}(?:[A-Fa-f0-9]{16})?-(?:image|video)-[a-f0-9]{32}\.(?:jpg|png|webp|mp4|webm)", filename)
            or not filename.startswith(product_id + "-" + kind + "-")):
        raise OrderError("Product media not found.", 404)
    return _media_dir() / filename


def _public_product(row) -> dict:
    result = dict(row)
    for kind in MEDIA_TYPES:
        filename = result.pop(f"{kind}_file", None)
        media_type = result.pop(f"{kind}_mime", None)
        result[f"{kind}_url"] = (f"/api/products/{result['id']}/media/{kind}"
                                  if filename and media_type else None)
    return result


def _validate_media(kind: str, media_type: str, content: bytes) -> str:
    if kind not in MEDIA_TYPES or media_type not in MEDIA_TYPES[kind]:
        raise OrderError("Unsupported image or video type.", 415)
    if not content or len(content) > MEDIA_MAX_BYTES[kind]:
        raise OrderError("Media file is empty or too large.", 413)
    extension, magic = MEDIA_TYPES[kind][media_type]
    valid = content.startswith(magic)
    if media_type == "image/png":
        valid = valid and len(content) > 24 and content[12:16] == b"IHDR"
    elif media_type == "image/webp":
        valid = valid and len(content) >= 16 and content[8:12] == b"WEBP"
    elif media_type == "image/jpeg":
        valid = valid and content.endswith(b"\xff\xd9")
    elif media_type == "video/mp4":
        valid = len(content) > 12 and content[4:8] == magic
    elif media_type == "video/webm":
        valid = valid and b"webm" in content[:512].lower()
    if not valid:
        raise OrderError("File contents do not match the selected image or video type.", 415)
    return extension


def format_pkr(cents):
    return f"PKR {cents // 100:,}.{cents % 100:02d}"


def draft_summary(order):
    """Show every detail the customer should review before confirming."""
    lines = [
        f"Draft {order['id']}",
        f"Customer: {order['customer_name']} ({order['customer_phone']})",
        "Items:",
    ]
    for item in order["items"]:
        lines.append(f"- {item['quantity']} x {item['name']} ({item['sku']}) "
                     f"at {format_pkr(item['unit_price_cents'])} = "
                     f"{format_pkr(item['quantity'] * item['unit_price_cents'])}")
    lines.extend([
        f"Delivery address: {order['delivery_address']}",
        f"Payment method: {order['payment_method']}",
        f"Total: {format_pkr(order['total_cents'])}",
        f"Reply CONFIRM {order['id']} if these details are correct.",
    ])
    return "\n".join(lines)


def phone_number(value):
    phone = re.sub(r"\D", "", str(value))
    if not 8 <= len(phone) <= 15:
        raise OrderError("Phone must have 8 to 15 digits, including country code.")
    return phone


def log(db, order_id, actor, event, **details):
    db.execute("INSERT INTO audit_events VALUES (?,?,?,?,?,?)",
               (uid(), order_id, actor, event, json.dumps(details), now()))


def queue_message(db, phone, body, *, order_id=None):
    if order_id is None:
        db.execute("INSERT INTO outbox(id,phone,body,status,next_attempt_at,created_at) VALUES(?,?,?,?,?,?)",
                   (uid(), phone, body, "PENDING", now(), now()))
    else:
        # Only explicitly linked live orders may later become eligible for a
        # verified WhatsApp sender. Legacy/simulated rows remain unscoped.
        db.execute("INSERT INTO outbox(id,phone,body,status,next_attempt_at,created_at,order_id) "
                   "VALUES(?,?,?,?,?,?,?)", (uid(), phone, body, "PENDING", now(), now(), order_id))


def list_notifications():
    """Expose order notice statuses without revealing recipient or message.

    Only notices tied to verified live WhatsApp orders may be sent by the
    separate delivery worker; unscoped legacy/simulator notices stay local.
    """
    with closing(connect()) as db:
        return [dict(row) for row in db.execute(
            "SELECT id, status, attempts, next_attempt_at, created_at FROM outbox "
            "ORDER BY created_at DESC, rowid DESC LIMIT 100"
        )]


def _low_stock_threshold(policy=None):
    if policy is not None:
        return policy.get("thresholds", {}).get("low_stock", 5)
    return max(1, int(os.getenv("SHOPSYNC_LOW_STOCK_THRESHOLD", "5")))


def _high_risk_threshold(policy=None):
    if policy is not None:
        return policy.get("thresholds", {}).get("high_risk_score", 50)
    return int(os.getenv("SHOPSYNC_RISK_THRESHOLD", "50"))


def _queue_low_stock_crossing(db, product, previous_quantity, new_quantity, *, order_id, policy=None):
    threshold = _low_stock_threshold(policy)
    if previous_quantity >= threshold > new_quantity:
        queue_agent_event(db, "stock.low", product["id"], {
            "product_id": product["id"], "sku": product["sku"],
            "stock_quantity": new_quantity, "threshold": threshold,
            "order_id": order_id,
        })


def _queue_stock_replenished(db, product, quantity, *, order_id=None):
    queue_agent_event(db, "stock.replenished", product["id"], {
        "product_id": product["id"], "quantity": quantity,
        "previous_stock": product["stock_qty"],
        "stock_quantity": product["stock_qty"] + quantity,
        "order_id": order_id,
    })


def customer(db, phone, name=None, inbound=False):
    phone = phone_number(phone)
    row = db.execute("SELECT * FROM customers WHERE phone=?", (phone,)).fetchone()
    if row:
        if inbound:
            db.execute("UPDATE customers SET last_inbound_at=? WHERE id=?", (now(), row["id"]))
        return row["id"]
    customer_id = uid()
    db.execute("INSERT INTO customers VALUES (?,?,?,?)",
               (customer_id, phone, name or phone, now() if inbound else None))
    return customer_id


def product_list():
    with closing(connect()) as db:
        return [_public_product(r) for r in db.execute(
            "SELECT * FROM products WHERE active=1 ORDER BY name")]


def add_product(sku="", name="", price_cents=-1, stock_qty=-1):
    sku = (sku or "").strip().upper()
    if not name.strip() or price_cents < 0 or stock_qty < 0 or len(sku) > 32:
        raise OrderError("Provide name, nonnegative price and stock, and a SKU up to 32 characters.")
    with transaction() as db:
        if sku and db.execute("SELECT 1 FROM products WHERE sku=?", (sku,)).fetchone():
            raise OrderError("SKU already exists.", 409)
        # product_ids is append-only; a deleted product's ID remains reserved.
        # PRIMARY KEY/UNIQUE constraints also protect concurrent processes.
        for _ in range(12):
            product_id = product_uid()
            if not re.fullmatch(r"[A-F0-9]{32}", product_id):
                raise OrderError("Unable to generate a product ID.", 503)
            assigned_sku = sku or "P" + product_id[:31]
            try:
                db.execute("INSERT INTO product_ids(id) VALUES (?)", (product_id,))
            except sqlite3.IntegrityError:
                continue
            try:
                db.execute("INSERT INTO products(id,sku,name,price_cents,stock_qty,active) "
                           "VALUES (?,?,?,?,?,1)",
                           (product_id, assigned_sku, name.strip(), price_cents, stock_qty))
            except sqlite3.IntegrityError:
                if sku:
                    raise OrderError("SKU already exists.", 409) from None
                continue
            log(db, None, "owner", "product_created", product_id=product_id,
                sku=assigned_sku, stock_qty=stock_qty)
            return _public_product(db.execute("SELECT * FROM products WHERE id=?",
                                              (product_id,)).fetchone())
        raise OrderError("Unable to assign a unique product ID; try again.", 503)


def create_product_with_image_from_owner_chat(name: str, price_cents: int,
                                              stock_qty: int, media_type: str,
                                              content: bytes, owner_id: str,
                                              client_request_id: str) -> dict:
    """Publish the image and product together with a durable owner chat key.

    The image is written before the SQLite commit; an uncommitted row cannot
    appear in the storefront, and a failed commit removes its image. A crash
    before commit can leave an unreferenced file but cannot publish a product
    without its picture. Retrying the key returns the original product.
    """
    if not isinstance(name, str):
        raise OrderError("Give this product a name of 1 to 100 characters.", 400)
    name = " ".join(name.split())
    if not 1 <= len(name) <= 100:
        raise OrderError("Give this product a name of 1 to 100 characters.", 400)
    if type(price_cents) is not int or not 0 <= price_cents <= 100_000_000:
        raise OrderError("Set an explicit price between PKR 0 and 1,000,000.", 400)
    if type(stock_qty) is not int or not 0 <= stock_qty <= 1_000_000:
        raise OrderError("Set the starting stock between 0 and 1,000,000.", 400)
    if (not isinstance(owner_id, str) or not 1 <= len(owner_id) <= 128
            or not isinstance(client_request_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{8,100}", client_request_id)):
        raise OrderError("An owner and unique chat request reference are required.", 400)
    extension = _validate_media("image", media_type, content)
    content_hash = hashlib.sha256(content).hexdigest()
    submission_hash = hashlib.sha256(json.dumps(
        [name, price_cents, stock_qty, media_type, content_hash],
        ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    marker = "OWNER_CHAT_PRODUCT:" + hashlib.sha256(
        (owner_id + "\x00" + client_request_id).encode("utf-8")
    ).hexdigest()
    destination = None
    temporary = None
    try:
        with transaction() as connection:
            previous = connection.execute(
                "SELECT event,actor,details FROM audit_events WHERE id=?", (marker,),
            ).fetchone()
            if previous is not None:
                try:
                    saved = json.loads(previous["details"])
                except (ValueError, TypeError):
                    raise OrderError("Product creation reference has already been used.", 409) from None
                if (previous["event"] != "owner_chat_product_created"
                        or previous["actor"] != "owner"
                        or saved.get("owner_id") != owner_id
                        or saved.get("submission_hash") != submission_hash):
                    raise OrderError("Product creation reference has already been used.", 409)
                return {"product": saved["product"], "already_applied": True}
            for _ in range(12):
                product_id = product_uid()
                if not re.fullmatch(r"[A-F0-9]{32}", product_id):
                    raise OrderError("Unable to generate a product ID.", 503)
                try:
                    connection.execute("INSERT INTO product_ids(id) VALUES(?)", (product_id,))
                except sqlite3.IntegrityError:
                    continue
                sku = "P" + product_id[:31]
                filename = f"{product_id}-image-{uuid.uuid4().hex}{extension}"
                destination = _media_path(product_id, "image", filename)
                temporary = _media_dir() / f".upload-{uuid.uuid4().hex}.tmp"
                connection.execute(
                    "INSERT INTO products(id,sku,name,price_cents,stock_qty,active,image_file,image_mime) "
                    "VALUES(?,?,?,?,?,1,?,?)",
                    (product_id, sku, name, price_cents, stock_qty, filename, media_type),
                )
                temporary.parent.mkdir(parents=True, exist_ok=True)
                with temporary.open("xb") as image:
                    image.write(content)
                    image.flush()
                    os.fsync(image.fileno())
                os.replace(temporary, destination)
                temporary = None
                product = _public_product(connection.execute(
                    "SELECT * FROM products WHERE id=?", (product_id,),
                ).fetchone())
                # Do not store image bytes, filename, or the owner message in
                # audit details. The file path is derived from a random ID.
                details = {"owner_id": owner_id, "submission_hash": submission_hash,
                           "product": product}
                connection.execute(
                    "INSERT INTO audit_events(id,order_id,actor,event,details,created_at) "
                    "VALUES(?,NULL,'owner','owner_chat_product_created',?,?)",
                    (marker, json.dumps(details), now()),
                )
                break
            else:
                raise OrderError("Unable to assign a unique product ID; try again.", 503)
        return {"product": product, "already_applied": False}
    except Exception as exc:
        if destination is not None:
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass
        if isinstance(exc, OSError):
            raise OrderError("Media storage is temporarily unavailable.", 503) from exc
        raise
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def update_product_price(product_id: str, new_price_cents: int,
                         expected_price_cents: int, actor: str = "owner",
                         action_key: str | None = None) -> dict:
    """Reprice an active product with owner-reviewed, replay-safe preconditions.

    The application authenticates the owner before calling this method. A
    unique action_key reserves one audit event in the *same SQLite transaction*
    as the price change, so retrying after a lost HTTP response cannot change
    the price a second time (even if it was changed again meanwhile).
    Existing order_items keep their original per-order unit_price_cents.
    """
    if not isinstance(product_id, str) or not re.fullmatch(r"[A-Fa-f0-9]{16}|[A-Fa-f0-9]{32}", product_id):
        raise OrderError("Product not found.", 404)
    product_id = product_id.upper()
    if (type(new_price_cents) is not int or not 0 <= new_price_cents <= 100_000_000
            or type(expected_price_cents) is not int
            or not 0 <= expected_price_cents <= 100_000_000):
        raise OrderError("Provide valid prices in cents between 0 and 100000000.")
    if action_key is not None and (not isinstance(action_key, str)
                                   or not 1 <= len(action_key) <= 128
                                   or action_key.strip() != action_key):
        raise OrderError("Invalid price action reference.")
    marker_id = ("PRICE_ACTION:" + hashlib.sha256(action_key.encode("utf-8")).hexdigest()
                 if action_key is not None else None)
    with transaction() as db:
        if marker_id:
            existing = db.execute("SELECT actor,event,details FROM audit_events WHERE id=?",
                                  (marker_id,)).fetchone()
            if existing:
                try:
                    details = json.loads(existing["details"])
                except (ValueError, TypeError):
                    raise OrderError("Price action reference already used.", 409) from None
                if (existing["event"] != "product_price_changed"
                        or existing["actor"] != actor
                        or details.get("product_id") != product_id
                        or details.get("expected_price_cents") != expected_price_cents
                        or details.get("new_price_cents") != new_price_cents):
                    raise OrderError("Price action reference already used.", 409)
                return {**details["product"], "previous_price_cents": expected_price_cents,
                        "already_applied": True}
        product = db.execute("SELECT * FROM products WHERE id=? AND active=1",
                             (product_id,)).fetchone()
        if product is None:
            raise OrderError("Product not found.", 404)
        if product["price_cents"] != expected_price_cents:
            raise OrderError("Product price changed since this action was proposed. Review it again.", 409)
        if new_price_cents == expected_price_cents:
            raise OrderError("New product price must differ from the current price.")
        updated = db.execute(
            "UPDATE products SET price_cents=? WHERE id=? AND active=1 AND price_cents=?",
            (new_price_cents, product_id, expected_price_cents),
        )
        if updated.rowcount != 1:
            raise OrderError("Product price changed since this action was proposed. Review it again.", 409)
        result = _public_product(db.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone())
        details = {"product_id": product_id, "sku": product["sku"],
                   "expected_price_cents": expected_price_cents,
                   "new_price_cents": new_price_cents, "product": result}
        if marker_id:
            db.execute("INSERT INTO audit_events VALUES (?,?,?,?,?,?)",
                       (marker_id, None, actor, "product_price_changed", json.dumps(details), now()))
        else:
            log(db, None, actor, "product_price_changed", **details)
        return {**result, "previous_price_cents": expected_price_cents,
                "already_applied": False}


def remove_product(product_id: str) -> dict:
    """Take a product off the shop while retaining prior order and stock history.

    Order items and stock movements reference products, so hard deletion would
    break those records. An archived product cannot be ordered or served in the
    public catalogue. Its immutable ID and SKU remain reserved in the ledger.
    """
    if not re.fullmatch(r"[A-Fa-f0-9]{16}|[A-Fa-f0-9]{32}", product_id):
        raise OrderError("Product not found.", 404)
    with transaction() as db:
        product = db.execute("SELECT * FROM products WHERE id=? AND active=1",
                             (product_id,)).fetchone()
        if product is None:
            raise OrderError("Product not found.", 404)
        db.execute("UPDATE products SET active=0,image_file=NULL,image_mime=NULL,"
                   "video_file=NULL,video_mime=NULL WHERE id=? AND active=1", (product_id,))
        log(db, None, "owner", "product_removed", product_id=product_id,
            sku=product["sku"])
        media_files = [(kind, product[f"{kind}_file"]) for kind in MEDIA_TYPES
                       if product[f"{kind}_file"]]
    # The ledger is committed first: an open Windows image stream should not
    # prevent removal from the shop even if cleanup must be retried later.
    for kind, filename in media_files:
        try:
            _media_path(product_id, kind, filename).unlink(missing_ok=True)
        except (OSError, OrderError):
            pass
    return {"id": product_id, "deleted": True}


def save_product_media(product_id: str, kind: str, media_type: str, content: bytes) -> dict:
    extension = _validate_media(kind, media_type, content)
    # Validate an old or new product ID before constructing filesystem paths.
    if not re.fullmatch(r"[A-Fa-f0-9]{16}|[A-Fa-f0-9]{32}", product_id):
        raise OrderError("Product not found.", 404)
    directory = _media_dir()
    filename = f"{product_id}-{kind}-{uuid.uuid4().hex}{extension}"
    destination = _media_path(product_id, kind, filename)
    temporary = directory / f".upload-{uuid.uuid4().hex}.tmp"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with temporary.open("xb") as media:
            media.write(content)
            media.flush()
            os.fsync(media.fileno())
        os.replace(temporary, destination)
        try:
            with transaction() as db:
                previous = db.execute("SELECT * FROM products WHERE id=? AND active=1",
                                      (product_id,)).fetchone()
                if previous is None:
                    raise OrderError("Product not found.", 404)
                old_name = previous[f"{kind}_file"]
                db.execute(f"UPDATE products SET {kind}_file=?, {kind}_mime=? WHERE id=?",
                           (filename, media_type, product_id))
                result = _public_product(db.execute("SELECT * FROM products WHERE id=?",
                                                    (product_id,)).fetchone())
            if old_name and old_name != filename:
                try:
                    _media_path(product_id, kind, old_name).unlink(missing_ok=True)
                except OSError:
                    pass  # A concurrent Windows reader may still have the old file open.
            return result
        except Exception:
            destination.unlink(missing_ok=True)
            raise
    except OrderError:
        raise
    except OSError as exc:
        raise OrderError("Media storage is temporarily unavailable.", 503) from exc
    finally:
        temporary.unlink(missing_ok=True)


def product_media(product_id: str, kind: str) -> tuple[Path, str]:
    if not re.fullmatch(r"[A-Fa-f0-9]{16}|[A-Fa-f0-9]{32}", product_id):
        raise OrderError("Product media not found.", 404)
    if kind not in MEDIA_TYPES:
        raise OrderError("Product media not found.", 404)
    with closing(connect()) as db:
        product = db.execute("SELECT * FROM products WHERE id=? AND active=1", (product_id,)).fetchone()
    if product is None:
        raise OrderError("Product media not found.", 404)
    filename, media_type = product[f"{kind}_file"], product[f"{kind}_mime"]
    if not filename or media_type not in MEDIA_TYPES[kind]:
        raise OrderError("Product media not found.", 404)
    path = _media_path(product_id, kind, filename)
    if not path.is_file():
        raise OrderError("Product media not found.", 404)
    return path, media_type


def restock_product(product_id, quantity, actor="owner"):
    if quantity <= 0:
        raise OrderError("Restock quantity must be positive.")
    with transaction() as db:
        product = db.execute("SELECT id,stock_qty FROM products WHERE id=? AND active=1",
                             (product_id,)).fetchone()
        if product is None:
            raise OrderError("Product not found.", 404)
        result = db.execute("UPDATE products SET stock_qty=stock_qty+? WHERE id=? AND active=1",
                            (quantity, product_id))
        if not result.rowcount:
            raise OrderError("Product not found.", 404)
        log(db, None, actor, "manual_restock", product_id=product_id, quantity=quantity)
        _queue_stock_replenished(db, product, quantity)
        return _public_product(db.execute("SELECT * FROM products WHERE id=?", (product_id,)).fetchone())


def restock_product_from_owner_chat(product_id: str, quantity: int,
                                    owner_id: str, client_request_id: str) -> dict:
    """Restock one existing product once for an authenticated owner's chat key.

    Mongo request receipts and chat history may be retried or expire. Reserve
    the durable key and update stock in the SAME SQLite transaction, so a
    response lost after commit cannot increment the product a second time.
    """
    if not isinstance(product_id, str) or not re.fullmatch(r"[A-Fa-f0-9]{16}|[A-Fa-f0-9]{32}", product_id):
        raise OrderError("Product not found.", 404)
    product_id = product_id.upper()
    if type(quantity) is not int or not 1 <= quantity <= 1000:
        raise OrderError("Add a whole-number quantity between 1 and 1000.", 400)
    if (not isinstance(owner_id, str) or not 1 <= len(owner_id) <= 128
            or not isinstance(client_request_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{8,100}", client_request_id)):
        raise OrderError("A valid owner and request reference are required.", 400)
    key = "RESTOCK_ACTION:" + hashlib.sha256(
        (owner_id + "\x00" + client_request_id).encode("utf-8")
    ).hexdigest()
    with transaction() as db:
        previous = db.execute(
            "SELECT actor,event,details FROM audit_events WHERE id=?", (key,)
        ).fetchone()
        if previous is not None:
            try:
                saved = json.loads(previous["details"])
            except (ValueError, TypeError):
                raise OrderError("Stock action reference has already been used.", 409) from None
            if (previous["actor"] != "owner" or previous["event"] != "owner_chat_restock"
                    or saved.get("owner_id") != owner_id
                    or saved.get("product_id") != product_id
                    or saved.get("quantity") != quantity):
                raise OrderError("Stock action reference has already been used.", 409)
            return {**saved, "already_applied": True}
        product = db.execute(
            "SELECT id,sku,name,stock_qty FROM products WHERE id=? AND active=1", (product_id,)
        ).fetchone()
        if product is None:
            raise OrderError("Product not found.", 404)
        # Cap the saved count and keep the addition within SQLite's integer range.
        if product["stock_qty"] > 1_000_000_000 - quantity:
            raise OrderError("Stock limit reached for this product.", 409)
        changed = db.execute(
            "UPDATE products SET stock_qty=stock_qty+? WHERE id=? AND active=1 "
            "AND stock_qty<=?", (quantity, product_id, 1_000_000_000-quantity),
        )
        if changed.rowcount != 1:
            raise OrderError("Product changed while restocking. Try again.", 409)
        saved = {"owner_id": owner_id, "product_id": product_id,
                 "sku": product["sku"], "name": product["name"],
                 "quantity": quantity, "stock_before": product["stock_qty"],
                 "stock_after": product["stock_qty"] + quantity}
        db.execute(
            "INSERT INTO audit_events(id,order_id,actor,event,details,created_at) "
            "VALUES(?,NULL,'owner','owner_chat_restock',?,?)",
            (key, json.dumps(saved), now()),
        )
        _queue_stock_replenished(db, product, quantity)
        return {**saved, "already_applied": False}


def order_view(db, order_id, requester_phone=None):
    order = db.execute("SELECT o.*, c.phone AS customer_phone, c.name AS customer_name "
                       "FROM orders o JOIN customers c ON c.id=o.customer_id WHERE o.id=?", (order_id,)).fetchone()
    if not order or (requester_phone and order["customer_phone"] != phone_number(requester_phone)):
        raise OrderError("Order not found.", 404)
    result = dict(order)
    # The original request is for replay protection, not part of the public
    # owner/customer order representation.
    result.pop("source_payload", None)
    result["risk_reasons"] = json.loads(result["risk_reasons"] or "[]")
    result["items"] = [dict(r) for r in db.execute("SELECT * FROM order_items WHERE order_id=?", (order_id,))]
    result["approval"] = next((dict(r) for r in db.execute(
        "SELECT * FROM approvals WHERE order_id=?", (order_id,))), None)
    result["return_request"] = next((dict(r) for r in db.execute(
        "SELECT * FROM return_requests WHERE order_id=?", (order_id,))), None)
    session = db.execute(
        "SELECT status FROM safepay_sandbox_sessions WHERE order_id=?", (order_id,)
    ).fetchone()
    shipment = db.execute("SELECT reference,status,consignment,updated_at FROM courier_shipments WHERE order_id=?", (order_id,)).fetchone()
    result["courier_shipment"] = dict(shipment) if shipment else None
    result["safepay_checkout"] = {"status": session["status"]} if session else None
    return result


def get_order(order_id, requester_phone=None):
    with closing(connect()) as db:
        return order_view(db, order_id, requester_phone)


def list_orders():
    with closing(connect()) as db:
        ids = [r[0] for r in db.execute("SELECT id FROM orders ORDER BY created_at DESC, rowid DESC")]
        return [order_view(db, item) for item in ids]


def _draft(db, phone, name, items, delivery_address, payment_method, channel, source_key, actor):
    clean_phone = phone_number(phone)
    source_payload = {
        "phone": clean_phone,
        "name": (name or "").strip(),
        "items": [{"product_id": product_id, "quantity": quantity}
                  for product_id, quantity in sorted(
                      (item["product_id"], item["quantity"]) for item in items)],
        "delivery_address": delivery_address.strip(),
        "payment_method": payment_method,
        "channel": channel,
    }
    existing = db.execute("SELECT id,source_payload FROM orders WHERE source_key=?", (source_key,)).fetchone()
    if existing:
        order = order_view(db, existing["id"])
        if order["customer_phone"] != clean_phone:
            raise OrderError("The source key belongs to a different order request.", 409)
        if existing["source_payload"] is None:
            # Pre-migration rows cannot reveal the original request after an
            # edit. Retain their previous current-order comparison instead.
            previous_payload = {
                "phone": order["customer_phone"], "name": source_payload["name"],
                "items": sorted(({"product_id": item["product_id"], "quantity": item["quantity"]}
                                 for item in order["items"]), key=lambda item: (item["product_id"], item["quantity"])),
                "delivery_address": order["delivery_address"],
                "payment_method": order["payment_method"], "channel": order["channel"],
            }
        else:
            previous_payload = json.loads(existing["source_payload"])
        if previous_payload != source_payload:
            raise OrderError("The source key belongs to a different order request.", 409)
        return order
    if not delivery_address.strip() or len(delivery_address) > 500:
        raise OrderError("Provide a delivery address (maximum 500 characters).")
    if payment_method in ("SANDBOX_CARD", "SAFEPAY_SANDBOX"):
        if channel != "owner":
            raise OrderError("Test payments are available only for owner-created orders.")
    elif payment_method not in ("COD", "BANK_TRANSFER"):
        raise OrderError("Payment method must be COD or BANK_TRANSFER.")
    if not items or len(items) > 25:
        raise OrderError("An order needs 1 to 25 distinct products.")
    if len({item["product_id"] for item in items}) != len(items):
        raise OrderError("List each product once with its total quantity.")
    resolved, total = [], 0
    for item in items:
        quantity = item["quantity"]
        if not 1 <= quantity <= 100:
            raise OrderError("Each quantity must be between 1 and 100.")
        p = db.execute("SELECT * FROM products WHERE id=? AND active=1", (item["product_id"],)).fetchone()
        if not p:
            raise OrderError("Product not found or inactive.", 404)
        if p["stock_qty"] < quantity:
            raise OrderError(f"Insufficient stock for {p['sku']}.", 409)
        resolved.append((p, quantity))
        total += p["price_cents"] * quantity
    if payment_method in ("SANDBOX_CARD", "SAFEPAY_SANDBOX") and total <= 0:
        raise OrderError("A test payment order needs a positive total.")
    customer_id = customer(db, clean_phone, name)
    order_id = uid()
    db.execute("INSERT INTO orders(id,customer_id,channel,status,delivery_address,payment_method,"
               "total_cents,source_key,created_at,updated_at,source_payload) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (order_id, customer_id, channel, "DRAFT", delivery_address.strip(),
                payment_method, total, source_key, now(), now(),
                json.dumps(source_payload, sort_keys=True, separators=(",", ":"))))
    for p, quantity in resolved:
        db.execute("INSERT INTO order_items VALUES(?,?,?,?,?,?)",
                   (order_id, p["id"], p["sku"], p["name"], p["price_cents"], quantity))
    log(db, order_id, actor, "draft_created", total_cents=total)
    return order_view(db, order_id)


def create_draft(phone, name, items, delivery_address, payment_method, source_key):
    with transaction() as db:
        return _draft(db, phone, name, items, delivery_address, payment_method,
                      "owner", source_key, "owner")


def create_storefront_draft(phone, name, items, delivery_address, payment_method, source_key):
    """Save one pending browser request without booking stock or a sale.

    The service boundary binds source_key to the immutable request. Only a
    later signed, sender-matched WhatsApp confirmation may confirm this draft.
    """
    with transaction() as db:
        return _draft(db, phone, name, items, delivery_address, payment_method,
                      "storefront", source_key, "customer")

def _edit_draft(db, order_id, items, address, actor, requester_phone=None, payment_method=None):
    order = order_view(db, order_id, requester_phone)
    if order["status"] != "DRAFT":
        raise OrderError("Only a draft can be edited.", 409)
    if order["channel"] == "storefront":
        # WhatsApp YES must book exactly the items, address and payment option
        # shown in the original opted-in browser request and Meta template.
        raise OrderError("A storefront confirmation quote cannot be edited; send a new request.", 409)
    if requester_phone is not None and order["payment_method"] in ("SANDBOX_CARD", "SAFEPAY_SANDBOX"):
        raise OrderError("Only the owner can edit a test payment order.", 403)
    if not address.strip() or len(address) > 500:
        raise OrderError("Provide a delivery address (maximum 500 characters).")
    method = payment_method or order["payment_method"]
    if method in ("SANDBOX_CARD", "SAFEPAY_SANDBOX"):
        if order["channel"] != "owner" or requester_phone is not None:
            raise OrderError("Test payments are available only for owner-created orders.")
    elif method not in ("COD", "BANK_TRANSFER"):
        raise OrderError("Payment method must be COD or BANK_TRANSFER.")
    if not items or len(items) > 25 or len({i["product_id"] for i in items}) != len(items):
        raise OrderError("Provide 1 to 25 distinct products.")
    resolved, total = [], 0
    for item in items:
        qty = item["quantity"]
        p = db.execute("SELECT * FROM products WHERE id=? AND active=1", (item["product_id"],)).fetchone()
        if not p or not 1 <= qty <= 100 or p["stock_qty"] < qty:
            raise OrderError("Invalid product, quantity, or insufficient stock.", 409)
        resolved.append((p, qty))
        total += p["price_cents"] * qty
    if method in ("SANDBOX_CARD", "SAFEPAY_SANDBOX") and total <= 0:
        raise OrderError("A test payment order needs a positive total.")
    db.execute("DELETE FROM order_items WHERE order_id=?", (order_id,))
    for p, qty in resolved:
        db.execute("INSERT INTO order_items VALUES(?,?,?,?,?,?)",
                   (order_id, p["id"], p["sku"], p["name"], p["price_cents"], qty))
    db.execute("UPDATE orders SET delivery_address=?,payment_method=?,total_cents=?,updated_at=? WHERE id=?",
               (address.strip(), method, total, now(), order_id))
    log(db, order_id, actor, "draft_edited", total_cents=total)
    return order_view(db, order_id)


def edit_draft(order_id, items, address, payment_method=None):
    with transaction() as db:
        return _edit_draft(db, order_id, items, address, "owner", payment_method=payment_method)


def _risk(db, order):
    # Explicit, reproducible review indicators; no claim of detecting fraud.
    reasons, score = [], 0
    if order["total_cents"] >= int(os.getenv("SHOPSYNC_RISK_AMOUNT_CENTS", "2000000")):
        score += 60
        reasons.append("Order total exceeds configured review amount")
    total_qty = db.execute("SELECT SUM(quantity) FROM order_items WHERE order_id=?", (order["id"],)).fetchone()[0]
    if total_qty >= 6:
        score += 25
        reasons.append("Large item quantity")
    previous = db.execute("SELECT COUNT(*) FROM orders WHERE customer_id=? AND status='CANCELLED'",
                          (order["customer_id"],)).fetchone()[0]
    if previous >= 2:
        score += 25
        reasons.append("Two or more previous cancellations")
    return min(score, 100), reasons or ["No configured review indicators matched"]


def _check_storefront_quote(db, order):
    """Never book a web draft after the quoted product price has changed."""
    if order["channel"] != "storefront":
        return
    for item in order["items"]:
        product = db.execute("SELECT price_cents FROM products WHERE id=? AND active=1",
                             (item["product_id"],)).fetchone()
        if product is None or product["price_cents"] != item["unit_price_cents"]:
            raise OrderError("Product price changed; request a fresh quote before confirming.", 409)

def _book(db, order, actor, policy=None):
    # Caller owns BEGIN IMMEDIATE. Order + inventory + sale commit or roll back together.
    _check_storefront_quote(db, order)
    for item in db.execute("SELECT * FROM order_items WHERE order_id=?", (order["id"],)):
        product = db.execute("SELECT id,sku,stock_qty FROM products WHERE id=? AND active=1",
                             (item["product_id"],)).fetchone()
        if product is None:
            raise OrderError(f"Product {item['sku']} is no longer available.", 409)
        result = db.execute("UPDATE products SET stock_qty=stock_qty-? WHERE id=? AND active=1 AND stock_qty>=?",
                            (item["quantity"], item["product_id"], item["quantity"]))
        if result.rowcount != 1:
            raise OrderError(f"Insufficient stock for {item['sku']}; order remains unconfirmed.", 409)
        db.execute("INSERT INTO stock_movements VALUES(?,?,?,?,?,?)",
                   (uid(), order["id"], item["product_id"], "CONFIRM", -item["quantity"], now()))
        _queue_low_stock_crossing(
            db, product, product["stock_qty"], product["stock_qty"] - item["quantity"],
            order_id=order["id"], policy=policy,
        )
    db.execute("INSERT INTO financial_entries VALUES(?,?,?,?,?)",
               (uid(), order["id"], "SALE", order["total_cents"], now()))
    db.execute("UPDATE orders SET status='CONFIRMED',updated_at=? WHERE id=?", (now(), order["id"]))
    log(db, order["id"], actor, "order_confirmed")
    queue_agent_event(db, "order.confirmed", order["id"], {
        "order_id": order["id"], "status": "CONFIRMED", "channel": order["channel"],
        "total_cents": order["total_cents"],
    })


def _confirm(db, order_id, actor, requester_phone=None, policy=None):
    order = order_view(db, order_id, requester_phone)
    if requester_phone is not None and order["payment_method"] in ("SANDBOX_CARD", "SAFEPAY_SANDBOX"):
        raise OrderError("Only the owner can confirm a test payment order.", 403)
    if order["status"] in ("CONFIRMED", "RISK_HOLD"):
        return order
    if order["status"] != "DRAFT":
        raise OrderError("Only a draft can be confirmed.", 409)
    if db.execute("SELECT 1 FROM order_items AS item LEFT JOIN products AS product "
                  "ON product.id=item.product_id WHERE item.order_id=? "
                  "AND (product.id IS NULL OR product.active=0) LIMIT 1",
                  (order_id,)).fetchone():
        raise OrderError("A product in this draft was removed; edit the draft before confirming.", 409)
    _check_storefront_quote(db, order)
    score, reasons = _risk(db, order)
    db.execute("UPDATE orders SET risk_score=?,risk_reasons=?,updated_at=? WHERE id=?",
               (score, json.dumps(reasons), now(), order_id))
    high_risk = score > _high_risk_threshold(policy)
    review_all = bool((policy or {}).get("approval_rules", {}).get("review_all_orders", False))
    if high_risk or review_all:
        db.execute("UPDATE orders SET status='RISK_HOLD' WHERE id=?", (order_id,))
        db.execute("INSERT INTO approvals(id,order_id,action,status,created_at) VALUES(?,?,?,?,?)",
                   (uid(), order_id, "HIGH_RISK_ORDER" if high_risk else "OWNER_ORDER_REVIEW", "PENDING", now()))
        log(db, order_id, actor, "risk_hold", score=score, reasons=reasons)
        queue_agent_event(db, "risk.held", order_id, {
            "order_id": order_id, "status": "RISK_HOLD", "risk_score": score,
            "reasons": reasons, "review_type": "high_risk" if high_risk else "owner_policy",
        })
    else:
        _book(db, order, actor, policy)
    return order_view(db, order_id)


def confirm(order_id, requester_phone=None, *, policy=None):
    with transaction() as db:
        return _confirm(db, order_id, "customer" if requester_phone else "owner", requester_phone,
                        policy=policy)


def simulate_payment(order_id, outcome, attempt_key):
    """Record a local, owner-triggered test result without contacting any bank.

    Only a confirmed, unpaid owner-created test order may receive a new result.
    BEGIN IMMEDIATE and the unique order/key constraint make retries safe even
    if two API workers receive the same attempt at once.
    """
    if outcome not in ("success", "decline") or not isinstance(attempt_key, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{8,100}", attempt_key):
        raise OrderError("Invalid local payment test request.")
    with transaction() as db:
        order = order_view(db, order_id)
        if order["channel"] != "owner" or order["payment_method"] != "SANDBOX_CARD":
            raise OrderError("Only owner-created test card orders support sandbox payments.", 409)
        existing = db.execute(
            "SELECT * FROM payment_attempts WHERE order_id=? AND attempt_key=?",
            (order_id, attempt_key),
        ).fetchone()
        if existing:
            if existing["outcome"] != outcome:
                raise OrderError("This attempt key already belongs to a different result.", 409)
            return {"order": order, "attempt": _public_sandbox_attempt(existing)}
        if order["status"] != "CONFIRMED" or order["payment_status"] != "UNPAID":
            raise OrderError("A new test payment requires a confirmed, unpaid order.", 409)
        if order["total_cents"] <= 0:
            raise OrderError("A test payment requires a positive order total.", 409)
        attempt_id = uid()
        db.execute(
            "INSERT INTO payment_attempts(id,order_id,attempt_key,outcome,amount_cents,created_at) "
            "VALUES(?,?,?,?,?,?)",
            (attempt_id, order_id, attempt_key, outcome, order["total_cents"], now()),
        )
        if outcome == "success":
            db.execute(
                "UPDATE orders SET payment_status='PAID_SANDBOX',updated_at=? WHERE id=?",
                (now(), order_id),
            )
        log(db, order_id, "owner", "sandbox_payment_" + outcome,
            amount_cents=order["total_cents"], mode="local_test", attempt_id=attempt_id)
        attempt = db.execute("SELECT * FROM payment_attempts WHERE id=?", (attempt_id,)).fetchone()
        return {"order": order_view(db, order_id), "attempt": _public_sandbox_attempt(attempt)}


def _public_sandbox_attempt(row):
    return {key: row[key] for key in ("id", "order_id", "outcome", "amount_cents", "created_at")} | {
        "mode": "local_test",
    }


def _safepay_order_ready(order):
    if order["channel"] != "owner" or order["payment_method"] != "SAFEPAY_SANDBOX":
        raise OrderError("Safepay test checkout is only for owner-created Safepay sandbox orders.", 409)
    if (order["status"] != "CONFIRMED" or order["payment_status"] != "UNPAID"
            or order["total_cents"] <= 0):
        raise OrderError("A positive, confirmed and unpaid order is required for Safepay test checkout.", 409)


def prepare_safepay_checkout(order_id, create_session):
    """Persist Safepay's tracker, rechecking the order after the HTTPS call.

    The order is never marked paid here. A repeat call reuses the same tracker;
    a concurrent second tracker is never returned or mapped to this order.
    """
    with closing(connect()) as db:
        order = order_view(db, order_id)
        _safepay_order_ready(order)
        existing = db.execute(
            "SELECT tracker FROM safepay_sandbox_sessions WHERE order_id=?", (order_id,)
        ).fetchone()
        if existing:
            return existing["tracker"]
    tracker = create_session(amount_cents=order["total_cents"], order_id=order_id)
    if not isinstance(tracker, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,200}", tracker):
        raise OrderError("Safepay sandbox returned an invalid tracker.", 502)
    with transaction() as db:
        current = order_view(db, order_id)
        _safepay_order_ready(current)
        if current["total_cents"] != order["total_cents"]:
            raise OrderError("Order amount changed; request checkout again.", 409)
        existing = db.execute(
            "SELECT tracker FROM safepay_sandbox_sessions WHERE order_id=?", (order_id,)
        ).fetchone()
        if existing:
            return existing["tracker"]
        try:
            db.execute(
                "INSERT INTO safepay_sandbox_sessions VALUES(?,?,?,'PKR','PENDING',?,?)",
                (order_id, tracker, order["total_cents"], now(), now()),
            )
        except sqlite3.IntegrityError as exc:
            raise OrderError("Safepay tracker already belongs to another order.", 409) from exc
        log(db, order_id, "owner", "safepay_checkout_started", mode="sandbox")
        return tracker


def pending_safepay_checkout(order_id):
    """Return only an internal existing checkout reference for owner reconciliation."""
    with closing(connect()) as db:
        order = order_view(db, order_id)
        _safepay_order_ready(order)
        session = db.execute(
            "SELECT tracker,amount_cents,status FROM safepay_sandbox_sessions WHERE order_id=?",
            (order_id,),
        ).fetchone()
        if session is None or session["status"] != "PENDING":
            raise OrderError("No pending Safepay test checkout to reconcile.", 409)
        return {"tracker": session["tracker"], "amount_cents": session["amount_cents"]}


def reconcile_terminal_safepay_checkout(order_id, tracker, provider_state):
    """Cancel an unpaid owner order only after verified terminal provider state.

    The provider was queried outside the transaction; recheck the still
    pending tracker and order under the write lock against webhook races.
    """
    if provider_state not in ("TRACKER_CANCELLED", "TRACKER_EXPIRED"):
        raise OrderError("Safepay checkout is still payable or awaiting its signed webhook.", 409)
    with transaction() as db:
        order = order_view(db, order_id)
        session = db.execute(
            "SELECT * FROM safepay_sandbox_sessions WHERE order_id=?", (order_id,)
        ).fetchone()
        if session is None or session["tracker"] != tracker or session["status"] != "PENDING":
            raise OrderError("Safepay checkout changed; check its payment status again.", 409)
        _safepay_order_ready(order)
        if session["currency"] != "PKR" or session["amount_cents"] != order["total_cents"]:
            raise OrderError("Safepay checkout amount changed; review payment.", 409)
        db.execute(
            "UPDATE safepay_sandbox_sessions SET status='CLOSED',updated_at=? WHERE order_id=?",
            (now(), order_id),
        )
        log(db, order_id, "owner", "safepay_terminal_checkout_reconciled",
            mode="sandbox", provider_state=provider_state)
        return _cancel(db, order_id, "owner")


def record_safepay_webhook(event, merchant_api_key):
    """Only called after signature verification; fail closed on mismatched facts.

    Safepay sessions and financial entries live in the same SQLite database.
    A webhook marks a separate payment status; it does NOT book another SALE.
    """
    received_key = event.get("merchant_api_key")
    if received_key is not None and (not isinstance(received_key, str) or not
                                      hmac.compare_digest(received_key, merchant_api_key)):
        raise OrderError("Safepay merchant reference mismatch.", 409)
    with transaction() as db:
        session = db.execute(
            "SELECT * FROM safepay_sandbox_sessions WHERE tracker=?", (event["tracker"],)
        ).fetchone()
        if session is None:
            raise OrderError("Unknown Safepay tracker.", 409)
        order = order_view(db, session["order_id"])
        if (order["payment_method"] != "SAFEPAY_SANDBOX" or order["channel"] != "owner"
                or event["currency"] != session["currency"]
                or event["amount_cents"] != session["amount_cents"]
                or event["amount_cents"] != order["total_cents"]
                or (event.get("order_id") is not None and event["order_id"] != order["id"])):
            raise OrderError("Safepay order or amount mismatch.", 409)
        seen = db.execute(
            "SELECT tracker FROM safepay_sandbox_events WHERE event_id=?", (event["event_id"],)
        ).fetchone()
        if seen:
            if seen["tracker"] != session["tracker"]:
                raise OrderError("Safepay event reference mismatch.", 409)
            return {"ok": True, "duplicate": True}
        if session["status"] == "PAID":
            result = {"ok": True, "duplicate": True}
        elif session["status"] == "REVIEW":
            result = {"ok": True, "review_required": True}
        elif order["status"] != "CONFIRMED" or order["payment_status"] != "UNPAID":
            # A late signed payment after cancellation or another state change
            # requires investigation; never restore a cancelled order or ship it.
            db.execute("UPDATE orders SET payment_status='PAYMENT_REQUIRES_REVIEW',updated_at=? WHERE id=?",
                       (now(), order["id"]))
            db.execute("UPDATE safepay_sandbox_sessions SET status='REVIEW',updated_at=? WHERE order_id=?",
                       (now(), order["id"]))
            log(db, order["id"], "safepay", "safepay_payment_review_required", mode="sandbox")
            result = {"ok": True, "review_required": True}
        else:
            db.execute("UPDATE orders SET payment_status='PAID_SAFEPAY_TEST',updated_at=? WHERE id=?",
                       (now(), order["id"]))
            db.execute("UPDATE safepay_sandbox_sessions SET status='PAID',updated_at=? WHERE order_id=?",
                       (now(), order["id"]))
            log(db, order["id"], "safepay", "safepay_payment_confirmed", mode="sandbox")
            result = {"ok": True, "paid": True}
        db.execute(
            "INSERT INTO safepay_sandbox_events VALUES(?,?,?,?)",
            (event["event_id"], event["tracker"], event["event_type"], now()),
        )
        return result


def decide_risk(order_id, approve, reason, *, policy=None):
    if not approve and not reason.strip():
        raise OrderError("Give a reason for rejecting this order.")
    with transaction() as db:
        order = order_view(db, order_id)
        if order["status"] in ("CONFIRMED", "REJECTED") and order["approval"]:
            return order
        if order["status"] != "RISK_HOLD":
            raise OrderError("This order is not awaiting risk review.", 409)
        if approve:
            _book(db, order, "owner", policy)  # Stock may have changed since the hold.
        else:
            db.execute("UPDATE orders SET status='REJECTED',updated_at=? WHERE id=?", (now(), order_id))
        db.execute("UPDATE approvals SET status=?,owner_reason=?,decided_at=? WHERE order_id=?",
                   ("APPROVED" if approve else "REJECTED", reason.strip(), now(), order_id))
        log(db, order_id, "owner", "risk_decision", approved=approve, reason=reason)
        if order["channel"] == "whatsapp":
            queue_message(db, order["customer_phone"],
                          f"Order {order_id} {'confirmed' if approve else 'rejected after review'}." +
                          (f" Reason: {reason.strip()}" if not approve and reason.strip() else ""),
                          order_id=order_id)
        return order_view(db, order_id)


def _cancel(db, order_id, actor, requester_phone=None):
    order = order_view(db, order_id, requester_phone)
    if requester_phone is not None and order["payment_method"] in ("SANDBOX_CARD", "SAFEPAY_SANDBOX"):
        raise OrderError("Only the owner can cancel a test payment order.", 403)
    shipment = order.get("courier_shipment")
    if shipment and shipment["status"] != "CANCELLED":
        raise OrderError("Cancel or resolve the TCS shipment before cancelling this order.", 409)
    if order["status"] == "CANCELLED":
        return order
    if order["status"] not in ("DRAFT", "RISK_HOLD", "CONFIRMED") or order["shipped_at"]:
        raise OrderError("Only an unshipped order can be cancelled.", 409)
    if (order["payment_method"] == "SAFEPAY_SANDBOX"
            and order["safepay_checkout"] is not None
            and order["safepay_checkout"]["status"] in ("PENDING", "REVIEW")):
        raise OrderError("Safepay test checkout is pending; review it before cancelling.", 409)
    return_request = order["return_request"]
    return_completed = (return_request is not None and return_request["kind"] == "RETURN"
                        and return_request["status"] == "COMPLETED")
    reversal_exists = db.execute(
        "SELECT 1 FROM financial_entries WHERE order_id=? AND kind IN ('REFUND','CANCELLATION')",
        (order_id,),
    ).fetchone() is not None
    if order["status"] == "CONFIRMED":
        if not return_completed:
            for item in order["items"]:
                product = db.execute("SELECT id,stock_qty FROM products WHERE id=?", (item["product_id"],)).fetchone()
                db.execute("UPDATE products SET stock_qty=stock_qty+? WHERE id=?",
                           (item["quantity"], item["product_id"]))
                db.execute("INSERT INTO stock_movements VALUES(?,?,?,?,?,?)",
                           (uid(), order_id, item["product_id"], "CANCEL", item["quantity"], now()))
                _queue_stock_replenished(db, product, item["quantity"], order_id=order_id)
        if not reversal_exists:
            db.execute("INSERT INTO financial_entries VALUES(?,?,?,?,?)",
                       (uid(), order_id, "CANCELLATION", -order["total_cents"], now()))
        if order["payment_method"] == "SANDBOX_CARD" and order["payment_status"] == "PAID_SANDBOX":
            db.execute("UPDATE orders SET payment_status='REFUNDED_SANDBOX' WHERE id=?", (order_id,))
            log(db, order_id, "owner", "sandbox_payment_refunded", mode="local_test")
        elif order["payment_method"] == "SAFEPAY_SANDBOX" and order["payment_status"] == "PAID_SAFEPAY_TEST":
            # Bookkeeping is reversed, but Safepay itself has NOT refunded the
            # sandbox transaction. The owner must handle it in its dashboard.
            db.execute("UPDATE orders SET payment_status='REFUND_REQUIRES_MANUAL_ACTION' WHERE id=?", (order_id,))
            log(db, order_id, "owner", "safepay_manual_refund_required", mode="sandbox")
    if return_request and return_request["status"] in ("PENDING", "APPROVED_AWAITING_RECEIPT"):
        db.execute("UPDATE return_requests SET status='CANCELLED',decided_at=? WHERE id=?",
                   (now(), return_request["id"]))
    db.execute("UPDATE orders SET status='CANCELLED',cancelled_reason='Requested by customer or owner',updated_at=? WHERE id=?",
               (now(), order_id))
    db.execute("UPDATE approvals SET status='CANCELLED',decided_at=? WHERE order_id=? AND status='PENDING'",
               (now(), order_id))
    log(db, order_id, actor, "order_cancelled")
    queue_agent_event(db, "order.cancelled", order_id, {
        "order_id": order_id, "status": "CANCELLED",
        "stock_restored": order["status"] == "CONFIRMED" and not return_completed,
    })
    if actor == "owner" and order["channel"] == "whatsapp":
        queue_message(db, order["customer_phone"], f"Order {order_id} has been cancelled.",
                      order_id=order_id)
    return order_view(db, order_id)


def cancel(order_id, requester_phone=None):
    with transaction() as db:
        return _cancel(db, order_id, "customer" if requester_phone else "owner", requester_phone)


def cancel_storefront_draft(order_id, requester_phone):
    """Treat NO as a decline of an unconfirmed storefront request only.

    YES and NO can arrive concurrently as signed webhooks. Guard the status
    within the SQLite write transaction so a late NO never undoes a sale.
    """
    with transaction() as db:
        order = order_view(db, order_id, requester_phone)
        if order["channel"] != "storefront":
            raise OrderError("Storefront order not found.", 404)
        if order["status"] not in ("DRAFT", "RISK_HOLD", "CANCELLED"):
            raise OrderError("An already confirmed order cannot be declined.", 409)
        return _cancel(db, order_id, "customer", requester_phone)

def mark_shipped(order_id, actor="owner", action_key=None, expected_snapshot=None):
    """Record local shipment once; keyed owner-chat approvals cannot claim another shipment."""
    if action_key is not None and (not isinstance(action_key, str)
                                   or not 1 <= len(action_key) <= 128
                                   or action_key.strip() != action_key):
        raise OrderError("Invalid shipment action reference.")
    marker_id = ("SHIP_ACTION:" + hashlib.sha256(action_key.encode("utf-8")).hexdigest()
                 if action_key is not None else None)
    with transaction() as db:
        order = order_view(db, order_id)
        if marker_id:
            marker = db.execute("SELECT order_id,actor,event,details FROM audit_events WHERE id=?",
                                (marker_id,)).fetchone()
            if marker:
                try:
                    details = json.loads(marker["details"])
                except (ValueError, TypeError):
                    raise OrderError("Shipment action reference already used.", 409) from None
                if (marker["order_id"] != order_id or marker["actor"] != actor
                        or marker["event"] != "order_shipped"
                        or details.get("order_id") != order_id):
                    raise OrderError("Shipment action reference already used.", 409)
                if order["status"] != "SHIPPED":
                    raise OrderError("Shipment state changed since this approval was applied.", 409)
                return order
        if order["status"] == "SHIPPED":
            if marker_id:
                raise OrderError("Order was shipped by another action. Review its current state.", 409)
            return order
        if expected_snapshot is not None:
            current = {
                "expected_status": order["status"],
                "expected_payment_status": order["payment_status"],
                "expected_payment_method": order["payment_method"],
                "expected_total_cents": order["total_cents"],
                "expected_return_request_id": (order["return_request"] or {}).get("id"),
                "expected_return_request_status": (order["return_request"] or {}).get("status"),
            }
            if (not isinstance(expected_snapshot, dict)
                    or any(key not in expected_snapshot
                           or type(expected_snapshot[key]) is not type(value)
                           or expected_snapshot[key] != value
                           for key, value in current.items())):
                raise OrderError("Order changed since shipment was proposed. Review it again.", 409)
        if order["status"] != "CONFIRMED":
            raise OrderError("Only a confirmed order can be marked shipped.", 409)
        existing_return = order.get("return_request")
        if existing_return and existing_return["status"] not in ("REJECTED", "CANCELLED"):
            raise OrderError("Resolve the existing return or refund request before marking this order shipped.", 409)
        if order["payment_method"] == "SANDBOX_CARD" and order["payment_status"] != "PAID_SANDBOX":
            raise OrderError("A local test card order must have a successful test payment before shipping.", 409)
        if order["payment_method"] == "SAFEPAY_SANDBOX" and order["payment_status"] != "PAID_SAFEPAY_TEST":
            raise OrderError("A signed Safepay test payment is required before shipping.", 409)
        db.execute("UPDATE orders SET status='SHIPPED',shipped_at=?,updated_at=? WHERE id=?",
                   (now(), now(), order_id))
        if marker_id:
            db.execute("INSERT INTO audit_events VALUES (?,?,?,?,?,?)",
                       (marker_id, order_id, actor, "order_shipped",
                        json.dumps({"order_id": order_id}), now()))
        else:
            log(db, order_id, actor, "order_shipped")
        if order["channel"] == "whatsapp":
            queue_message(db, order["customer_phone"], f"Order {order_id} has been marked shipped.",
                          order_id=order_id)
        return order_view(db, order_id)


def _request_return(db, order_id, kind, reason, actor, requester_phone=None, *, policy=None):
    order = order_view(db, order_id, requester_phone)
    if order["status"] not in ("CONFIRMED", "SHIPPED"):
        raise OrderError("Only confirmed or shipped orders qualify.", 409)
    if (order["status"] == "CONFIRMED" and order.get("courier_shipment")
            and order["courier_shipment"]["status"] != "CANCELLED"):
        raise OrderError("Cancel the unshipped TCS booking before requesting a return or refund.", 409)

    if order["payment_method"] == "SAFEPAY_SANDBOX" and order["payment_status"] != "PAID_SAFEPAY_TEST":
        raise OrderError("A Safepay test payment is needed before a return or refund request.", 409)
    existing = order["return_request"]
    if existing:
        if existing["kind"] == kind and existing["reason"] == reason.strip():
            return order
        raise OrderError("A return or refund request already exists for this order.", 409)
    if kind not in ("RETURN", "REFUND") or not reason.strip():
        raise OrderError("Choose RETURN or REFUND and give a reason.")
    window_start = datetime.fromisoformat(order["shipped_at"] or order["created_at"])
    # Real customer and owner requests use the saved brand policy. Keep the
    # environment fallback for older standalone UC-4 simulator callers.
    days = (policy.get("return_policy", {}).get("return_days", 14)
            if policy is not None else int(os.getenv("SHOPSYNC_RETURN_DAYS", "14")))
    if isinstance(days, bool) or not isinstance(days, int) or days < 1 or days > 3650:
        raise OrderError("Return policy is unavailable; ask the owner to review it.", 503)
    if datetime.now(timezone.utc) > window_start + timedelta(days=days):
        raise OrderError("Request is outside the return window.", 409)
    db.execute("INSERT INTO return_requests(id,order_id,kind,reason,status,created_at) VALUES(?,?,?,?,?,?)",
               (uid(), order_id, kind, reason.strip()[:500], "PENDING", now()))
    log(db, order_id, actor, "return_requested", kind=kind)
    return order_view(db, order_id)


def request_return(order_id, kind, reason, requester_phone=None, *, policy=None):
    with transaction() as db:
        return _request_return(db, order_id, kind, reason,
                               "customer" if requester_phone else "owner", requester_phone,
                               policy=policy)


def _refund_entry(db, order):
    # Bookkeeping reversal only; no real gateway refund is performed here.
    db.execute("INSERT INTO financial_entries VALUES(?,?,?,?,?)",
               (uid(), order["id"], "REFUND", -order["total_cents"], now()))
    status = "REFUND_REQUIRES_MANUAL_ACTION"
    if order["payment_method"] == "SANDBOX_CARD":
        status = "REFUNDED_SANDBOX" if order["payment_status"] == "PAID_SANDBOX" else "UNPAID"
    db.execute("UPDATE orders SET payment_status=?,updated_at=? WHERE id=?",
               (status, now(), order["id"]))
    if status == "REFUNDED_SANDBOX":
        log(db, order["id"], "owner", "sandbox_payment_refunded", mode="local_test")


def execute_approved_refund(order_id: str, reason: str, expected_snapshot: dict,
                            action_key: str, *, policy=None) -> dict:
    """Commit a verified, owner-approved refund in one replay-safe transaction.

    A pending return request and its decision are committed together. The
    audit marker and the financial reversal share the same SQLite transaction:
    a process interrupted before its Mongo status update can retry without
    issuing a second reversal or claiming somebody else's refund as its own.
    Safepay records a manual provider obligation; this does not transfer money.
    """
    if not isinstance(order_id, str) or not re.fullmatch(r"[A-F0-9]{16}", order_id):
        raise OrderError("Order not found.", 404)
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        raise OrderError("Give a refund reason (maximum 500 characters).")
    if (not isinstance(action_key, str) or not 1 <= len(action_key) <= 128
            or action_key.strip() != action_key):
        raise OrderError("Invalid refund action reference.")
    if not isinstance(expected_snapshot, dict) or expected_snapshot.get("order_id") != order_id:
        raise OrderError("Refund proposal is missing its exact order snapshot.", 409)
    snapshot_fields = (
        "expected_status", "expected_payment_status", "expected_payment_method",
        "expected_total_cents", "expected_return_request_id",
        "expected_return_request_status",
    )
    snapshot = {key: expected_snapshot.get(key) for key in snapshot_fields}
    marker_id = "REFUND_ACTION:" + hashlib.sha256(action_key.encode("utf-8")).hexdigest()
    clean_reason = reason.strip()
    with transaction() as db:
        order = order_view(db, order_id)
        marker = db.execute("SELECT order_id,actor,event,details FROM audit_events WHERE id=?",
                            (marker_id,)).fetchone()
        if marker:
            try:
                details = json.loads(marker["details"])
            except (TypeError, ValueError):
                raise OrderError("Refund action reference already used.", 409) from None
            if (marker["order_id"] != order_id or marker["actor"] != "owner-chat"
                    or marker["event"] != "owner_chat_refund"
                    or details.get("order_id") != order_id
                    or details.get("reason") != clean_reason
                    or details.get("snapshot") != snapshot):
                raise OrderError("Refund action reference already used.", 409)
            return {**order, "already_applied": True}

        current = {
            "expected_status": order["status"],
            "expected_payment_status": order["payment_status"],
            "expected_payment_method": order["payment_method"],
            "expected_total_cents": order["total_cents"],
            "expected_return_request_id": (order["return_request"] or {}).get("id"),
            "expected_return_request_status": (order["return_request"] or {}).get("status"),
        }
        if any(key not in expected_snapshot or type(snapshot[key]) is not type(value)
               or snapshot[key] != value for key, value in current.items()):
            raise OrderError("Order or refund state changed since this action was proposed. Review it again.", 409)
        if order["status"] not in ("CONFIRMED", "SHIPPED"):
            raise OrderError("Only confirmed or shipped orders qualify for a refund.", 409)
        if ((order["payment_method"], order["payment_status"]) not in {
            ("SANDBOX_CARD", "PAID_SANDBOX"), ("SAFEPAY_SANDBOX", "PAID_SAFEPAY_TEST"),
        }):
            raise OrderError("A verified paid test card or Safepay sandbox order is required for this action.", 409)

        existing = order["return_request"]
        if existing:
            if existing["kind"] != "REFUND" or existing["status"] != "PENDING":
                raise OrderError("An incompatible return or refund request already exists.", 409)
            request_id = existing["id"]
        else:
            requested = _request_return(db, order_id, "REFUND", clean_reason, "owner",
                                        policy=policy)
            request_id = requested["return_request"]["id"]
        _refund_entry(db, order)
        db.execute("UPDATE return_requests SET status='COMPLETED',owner_reason=?,decided_at=? WHERE id=? AND status='PENDING'",
                   (clean_reason, now(), request_id))
        log(db, order_id, "owner", "return_decision", approved=True, kind="REFUND")
        if order["channel"] == "whatsapp":
            queue_message(db, order["customer_phone"],
                          f"Your refund request for {order_id} was approved. "
                          "Payment reimbursement still needs owner follow-up.", order_id=order_id)
        db.execute("INSERT INTO audit_events VALUES (?,?,?,?,?,?)",
                   (marker_id, order_id, "owner-chat", "owner_chat_refund",
                    json.dumps({"order_id": order_id, "reason": clean_reason,
                                "snapshot": snapshot}, sort_keys=True), now()))
        return {**order_view(db, order_id), "already_applied": False}


def decide_return(request_id, approve, reason):
    with transaction() as db:
        row = db.execute("SELECT * FROM return_requests WHERE id=?", (request_id,)).fetchone()
        if not row:
            raise OrderError("Request not found.", 404)
        order = order_view(db, row["order_id"])
        if order["status"] == "CANCELLED" or row["status"] == "CANCELLED":
            raise OrderError("Cancelled orders cannot receive return or refund decisions.", 409)
        if row["status"] != "PENDING":
            return order
        if not approve and not reason.strip():
            raise OrderError("A rejection reason is required for a return or refund.")
        status = "REJECTED"
        if approve:
            status = "APPROVED_AWAITING_RECEIPT" if row["kind"] == "RETURN" else "COMPLETED"
            if row["kind"] == "REFUND":
                _refund_entry(db, order)
        db.execute("UPDATE return_requests SET status=?,owner_reason=?,decided_at=? WHERE id=?",
                   (status, reason.strip(), now(), request_id))
        log(db, order["id"], "owner", "return_decision", approved=approve, kind=row["kind"])
        if order["channel"] == "whatsapp":
            if approve and row["kind"] == "REFUND" and order["payment_method"] != "SANDBOX_CARD":
                notice = (f"Your refund request for {order['id']} was approved. "
                          "Payment reimbursement still needs owner follow-up.")
            else:
                notice = (f"Your {row['kind'].lower()} request for {order['id']} "
                          f"is {status.lower().replace('_',' ')}." +
                          (f" Reason: {reason.strip()}" if not approve else ""))
            queue_message(db, order["customer_phone"],
                          notice, order_id=order["id"])
        return order_view(db, order["id"])


def receive_return(request_id, accept, reason=""):
    with transaction() as db:
        row = db.execute("SELECT * FROM return_requests WHERE id=?", (request_id,)).fetchone()
        if not row:
            raise OrderError("Request not found.", 404)
        order = order_view(db, row["order_id"])
        if order["status"] == "CANCELLED" or row["status"] == "CANCELLED":
            raise OrderError("Cancelled orders cannot receive returned items.", 409)
        if row["status"] in ("COMPLETED", "REJECTED_AFTER_INSPECTION"):
            return order
        if row["kind"] != "RETURN" or row["status"] != "APPROVED_AWAITING_RECEIPT":
            raise OrderError("Return is not awaiting item inspection.", 409)
        if not accept and not reason.strip():
            raise OrderError("A reason is required when rejecting a returned item.")
        if accept:
            for item in order["items"]:
                product = db.execute("SELECT id,stock_qty FROM products WHERE id=?", (item["product_id"],)).fetchone()
                db.execute("UPDATE products SET stock_qty=stock_qty+? WHERE id=?",
                           (item["quantity"], item["product_id"]))
                db.execute("INSERT INTO stock_movements VALUES(?,?,?,?,?,?)",
                           (uid(), order["id"], item["product_id"], "RETURN", item["quantity"], now()))
                _queue_stock_replenished(db, product, item["quantity"], order_id=order["id"])
            _refund_entry(db, order)
        status = "COMPLETED" if accept else "REJECTED_AFTER_INSPECTION"
        db.execute("UPDATE return_requests SET status=?,owner_reason=?,received_at=? WHERE id=?",
                   (status, row["owner_reason"] if accept else reason.strip(), now(), request_id))
        log(db, order["id"], "owner", "return_inspected", accepted=accept, reason=reason.strip())
        if order["channel"] == "whatsapp":
            queue_message(db, order["customer_phone"],
                          f"Return for {order['id']} {status.lower().replace('_',' ')}." +
                          (f" Reason: {reason.strip()}" if not accept else ""),
                          order_id=order["id"])
        return order_view(db, order["id"])


def financial_summary():
    with closing(connect()) as db:
        entries = [dict(r) for r in db.execute("SELECT * FROM financial_entries ORDER BY created_at DESC")]
        return {"entries": entries, "booked_net_cents": sum(x["amount_cents"] for x in entries)}


def audit_log():
    with closing(connect()) as db:
        return [dict(r) for r in db.execute("SELECT * FROM audit_events ORDER BY created_at DESC, rowid DESC LIMIT 200")]


def chat(message_id, phone, text, name="", live=False, *, policy=None,
         queue_outbound=True):
    phone = phone_number(phone)
    with transaction() as db:
        old = db.execute("SELECT phone,body,response FROM inbound_messages WHERE message_id=?", (message_id,)).fetchone()
        if old:
            if old["phone"] != phone or old["body"] != text[:2000]:
                raise OrderError("Message ID belongs to a different customer request.", 409)
            return old["response"]
        customer(db, phone, name, inbound=live)
        parts = text.strip().split(maxsplit=2)
        cmd = parts[0].upper() if parts else ""
        # A failed multi-product confirmation may have written one stock row.
        # Roll back the command while still remembering the error reply for webhook deduplication.
        db.execute("SAVEPOINT chat_operation")
        try:
            if cmd == "ORDER":
                match = re.fullmatch(r"ORDER\s+(\S+)\s+(\d+)\s*\|\s*([^|]+)\s*\|\s*([^|]+)",
                                     text.strip(), re.I | re.S)
                if not match:
                    raise OrderError("Choose payment method: ORDER SKU QUANTITY | delivery address | COD or BANK_TRANSFER")
                sku, quantity, address, payment = match.groups()
                if len(quantity) > 3:
                    raise OrderError("Quantity must be between 1 and 100.")
                payment_method = payment.strip().upper().replace(" ", "_")
                p = db.execute("SELECT id FROM products WHERE sku=? AND active=1", (sku.upper(),)).fetchone()
                if not p:
                    raise OrderError("Unknown SKU. Ask the owner for the product code.", 404)
                order = _draft(db, phone, name, [{"product_id": p["id"], "quantity": int(quantity)}],
                               address, payment_method, "whatsapp" if live else "simulation", "chat:" + message_id,
                               "customer")
                reply = draft_summary(order)
            elif cmd == "EDIT":
                match = re.fullmatch(r"EDIT\s+(\S+)\s+(\S+)\s+(\d+)\s*\|\s*([^|]+)\s*\|\s*([^|]+)",
                                     text.strip(), re.I | re.S)
                if not match:
                    raise OrderError("Use: EDIT ORDER_ID SKU QUANTITY | delivery address | COD or BANK_TRANSFER")
                order_id, sku, quantity, address, payment = match.groups()
                if len(quantity) > 3:
                    raise OrderError("Quantity must be between 1 and 100.")
                p = db.execute("SELECT id FROM products WHERE sku=? AND active=1", (sku.upper(),)).fetchone()
                if not p:
                    raise OrderError("Unknown SKU.", 404)
                if live and order_view(db, order_id.upper(), phone)["channel"] != "whatsapp":
                    raise OrderError("Only a WhatsApp draft can be edited by this command.", 409)
                edited = _edit_draft(db, order_id.upper(), [{"product_id": p["id"], "quantity": int(quantity)}],
                                     address, "customer", phone,
                                     payment_method=payment.strip().upper().replace(" ", "_"))
                reply = draft_summary(edited)
            elif cmd in ("CONFIRM", "STATUS", "CANCEL") and len(parts) >= 2:
                order_id = parts[1].upper()
                if cmd == "CONFIRM":
                    if live and order_view(db, order_id, phone)["channel"] != "whatsapp":
                        # A browser quote must still be accepted through its
                        # signed, contextual Meta template decision.
                        raise OrderError("Reply to the matching website order prompt to confirm.", 409)
                    order = _confirm(db, order_id, "customer", phone, policy=policy)
                elif cmd == "CANCEL":
                    if (live and (draft := order_view(db, order_id, phone))["status"] == "DRAFT"
                            and draft["channel"] != "whatsapp"):
                        raise OrderError("This draft needs its original channel for cancellation.", 409)
                    order = _cancel(db, order_id, "customer", phone)
                else:
                    order = order_view(db, order_id, phone)
                reply = f"Order {order_id}: {order['status']}."
                if order["status"] == "RISK_HOLD":
                    reply += " Awaiting owner review; no stock or sale has been recorded."
                request = order["return_request"]
                if request:
                    reply += f" {request['kind'].title()} request: {request['status'].replace('_', ' ').lower()}."
                    if request["status"] in ("REJECTED", "REJECTED_AFTER_INSPECTION") and request["owner_reason"]:
                        reply += f" Reason: {request['owner_reason']}"
            elif cmd in ("RETURN", "REFUND") and len(parts) == 3:
                order = _request_return(db, parts[1].upper(), cmd, parts[2], "customer", phone,
                                        policy=policy)
                reply = f"{cmd.title()} request for {order['id']} recorded for owner review."
            else:
                reply = ("Commands: ORDER SKU QTY | address | COD or BANK_TRANSFER; "
                         "EDIT ORDER_ID SKU QTY | address | COD or BANK_TRANSFER; CONFIRM ORDER_ID; STATUS ORDER_ID; "
                         "CANCEL ORDER_ID; RETURN ORDER_ID reason; REFUND ORDER_ID reason.")
        except OrderError as exc:
            db.execute("ROLLBACK TO SAVEPOINT chat_operation")
            reply = exc.message
        finally:
            db.execute("RELEASE SAVEPOINT chat_operation")
        db.execute("INSERT INTO inbound_messages VALUES (?,?,?,?,?)",
                   (message_id, phone, text[:2000], reply, now()))
        if live and queue_outbound:
            queue_message(db, phone, reply)
        return reply



def reserve_tcs_booking(order_id):
    """Persist intent before a network call; concurrent/replayed calls cannot book again."""
    with transaction() as db:
        order=order_view(db,order_id)
        if order["courier_shipment"]:
            raise OrderError("A TCS attempt already exists. Track it or check the merchant portal; do not book twice.",409)
        if order["status"] != "CONFIRMED" or order.get("return_request"):
            raise OrderError("TCS booking requires a confirmed order without a return request.",409)
        if order["payment_method"] != "COD":
            raise OrderError("This production TCS COD integration accepts COD orders only.",409)
        db.execute("INSERT INTO courier_shipments VALUES(?,?,?,?,?)",(order_id,order_id,"BOOKING",None,now()))
        db.execute("UPDATE orders SET status='SHIPMENT_PENDING',updated_at=? WHERE id=?",(now(),order_id))
        log(db,order_id,"owner","tcs_booking_requested")
        return order


def finish_tcs_booking(order_id,consignment=None):
    with transaction() as db:
        order=order_view(db,order_id)
        shipment=order["courier_shipment"]
        if not shipment or shipment["status"] not in ("BOOKING", "UNCERTAIN") or shipment["consignment"]:
            raise OrderError("TCS attempt cannot be changed automatically.",409)
        state="BOOKED" if consignment else "UNCERTAIN"
        db.execute("UPDATE courier_shipments SET status=?,consignment=?,updated_at=? WHERE order_id=?",(state,consignment,now(),order_id))
        if consignment:
            db.execute("UPDATE orders SET status='CONFIRMED',updated_at=? WHERE id=?",(now(),order_id))
        log(db,order_id,"owner","tcs_booking_"+state.lower())
        return order_view(db,order_id)


def reserve_tcs_cancel(order_id):
    with transaction() as db:
        order=order_view(db,order_id)
        shipment=order["courier_shipment"]
        if not shipment or shipment["status"] != "BOOKED" or order["status"] != "CONFIRMED":
            raise OrderError("Only an unshipped, confirmed TCS booking can be cancelled here.",409)
        db.execute("UPDATE courier_shipments SET status='CANCELLING',updated_at=? WHERE order_id=?",(now(),order_id))
        db.execute("UPDATE orders SET status='SHIPMENT_PENDING',updated_at=? WHERE id=?",(now(),order_id))
        return shipment["consignment"]


def finish_tcs_cancel(order_id,confirmed=False,rejected=False):
    with transaction() as db:
        state="CANCELLED" if confirmed else ("BOOKED" if rejected else "UNCERTAIN")
        db.execute("UPDATE courier_shipments SET status=?,updated_at=? WHERE order_id=? AND status='CANCELLING'",(state,now(),order_id))
        if confirmed or rejected:
            db.execute("UPDATE orders SET status='CONFIRMED',updated_at=? WHERE id=?",(now(),order_id))
        log(db,order_id,"owner","tcs_cancellation_"+state.lower())
        return order_view(db,order_id)



def resolve_tcs_cancellation(order_id,outcome,evidence):
    with transaction() as db:
        order=order_view(db,order_id)
        shipment=order.get("courier_shipment")
        if (not shipment or shipment["status"] not in ("UNCERTAIN","CANCELLING")
                or not shipment["consignment"] or order["status"] != "SHIPMENT_PENDING"):
            raise OrderError("No uncertain TCS cancellation is awaiting resolution.",409)
        if outcome not in ("active","cancelled") or not 10 <= len(evidence.strip()) <= 500:
            raise OrderError("Confirm the TCS portal outcome and record the verification evidence.")
        state="CANCELLED" if outcome=="cancelled" else "BOOKED"
        db.execute("UPDATE courier_shipments SET status=?,updated_at=? WHERE order_id=?",(state,now(),order_id))
        db.execute("UPDATE orders SET status='CONFIRMED',updated_at=? WHERE id=?",(now(),order_id))
        log(db,order_id,"owner","tcs_cancellation_manually_resolved",outcome=outcome,evidence=evidence.strip())
        return order_view(db,order_id)
