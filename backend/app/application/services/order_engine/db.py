import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


def database_path():
    return Path(os.getenv("SHOPSYNC_DB", "data/shopsync-orders.sqlite3"))


def connect():
    if uses_mongodb():
        from .mongo_ledger import MongoLedgerConnection
        return MongoLedgerConnection(writable=False)
    return sqlite_connect()


def uses_mongodb():
    from ....core.config import get_settings
    # An explicit legacy ledger path remains supported for offline migration
    # and existing disposable tests. The integrated application uses MongoDB.
    return bool(get_settings().mongodb_uri) and not os.getenv("SHOPSYNC_DB")


def sqlite_connect():
    path = database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=10000")
    db.execute("PRAGMA journal_mode=WAL")
    return db


@contextmanager
def transaction():
    if uses_mongodb():
        from .mongo_ledger import mongo_transaction
        with mongo_transaction() as db:
            yield db
        return
    db = connect()
    try:
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def initialize():
    if uses_mongodb():
        from .mongo_ledger import initialize_mongo
        initialize_mongo()
        return
    with closing(connect()) as db:
        initialize_connection(db)


def initialize_connection(db):
    """Build the relational validation/query projection, without disk I/O."""
    if True:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS courier_shipments (
          order_id TEXT PRIMARY KEY REFERENCES orders(id), reference TEXT NOT NULL UNIQUE,
          status TEXT NOT NULL, consignment TEXT, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS products (
          id TEXT PRIMARY KEY, sku TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
          price_cents INTEGER NOT NULL CHECK(price_cents >= 0),
          stock_qty INTEGER NOT NULL CHECK(stock_qty >= 0), active INTEGER NOT NULL DEFAULT 1,
          image_file TEXT, image_mime TEXT, video_file TEXT, video_mime TEXT
        );
        -- Keep all issued product IDs reserved even if a product is removed later.
        CREATE TABLE IF NOT EXISTS product_ids (id TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS customers (
          id TEXT PRIMARY KEY, phone TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
          last_inbound_at TEXT
        );
        CREATE TABLE IF NOT EXISTS orders (
          id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES customers(id),
          channel TEXT NOT NULL, status TEXT NOT NULL, delivery_address TEXT NOT NULL,
          payment_method TEXT NOT NULL, payment_status TEXT NOT NULL DEFAULT 'UNPAID',
          total_cents INTEGER NOT NULL, risk_score INTEGER, risk_reasons TEXT,
          source_key TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          shipped_at TEXT, cancelled_reason TEXT, source_payload TEXT
        );
        CREATE TABLE IF NOT EXISTS order_items (
          order_id TEXT NOT NULL REFERENCES orders(id), product_id TEXT NOT NULL REFERENCES products(id),
          sku TEXT NOT NULL, name TEXT NOT NULL, unit_price_cents INTEGER NOT NULL,
          quantity INTEGER NOT NULL CHECK(quantity > 0), PRIMARY KEY(order_id, product_id)
        );
        CREATE TABLE IF NOT EXISTS approvals (
          id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id),
          action TEXT NOT NULL, status TEXT NOT NULL, owner_reason TEXT,
          created_at TEXT NOT NULL, decided_at TEXT,
          UNIQUE(order_id, action)
        );
        CREATE TABLE IF NOT EXISTS return_requests (
          id TEXT PRIMARY KEY, order_id TEXT NOT NULL UNIQUE REFERENCES orders(id),
          kind TEXT NOT NULL, reason TEXT NOT NULL, status TEXT NOT NULL,
          owner_reason TEXT, created_at TEXT NOT NULL, decided_at TEXT, received_at TEXT
        );
        CREATE TABLE IF NOT EXISTS stock_movements (
          id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id),
          product_id TEXT NOT NULL REFERENCES products(id), kind TEXT NOT NULL,
          change_qty INTEGER NOT NULL, created_at TEXT NOT NULL,
          UNIQUE(order_id, product_id, kind)
        );
        CREATE TABLE IF NOT EXISTS financial_entries (
          id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id),
          kind TEXT NOT NULL, amount_cents INTEGER NOT NULL, created_at TEXT NOT NULL,
          UNIQUE(order_id, kind)
        );
        -- Local test payments never contact a provider or transfer funds.
        -- The durable attempt key prevents duplicate simulated results on retry.
        CREATE TABLE IF NOT EXISTS payment_attempts (
          id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id),
          attempt_key TEXT NOT NULL, outcome TEXT NOT NULL CHECK(outcome IN ('success', 'decline')),
          amount_cents INTEGER NOT NULL CHECK(amount_cents > 0), created_at TEXT NOT NULL,
          UNIQUE(order_id, attempt_key)
        );
        -- Safepay checkout is a DIFFERENT, provider-backed sandbox test.
        -- Only an authenticated and amount-matched provider webhook can mark it paid.
        CREATE TABLE IF NOT EXISTS safepay_sandbox_sessions (
          order_id TEXT PRIMARY KEY REFERENCES orders(id),
          tracker TEXT NOT NULL UNIQUE,
          amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
          currency TEXT NOT NULL CHECK(currency = 'PKR'),
          status TEXT NOT NULL CHECK(status IN ('PENDING', 'PAID', 'REVIEW', 'CLOSED')),
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS safepay_sandbox_events (
          event_id TEXT PRIMARY KEY, tracker TEXT NOT NULL,
          event_type TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit_events (
          id TEXT PRIMARY KEY, order_id TEXT, actor TEXT NOT NULL, event TEXT NOT NULL,
          details TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS inbound_messages (
          message_id TEXT PRIMARY KEY, phone TEXT NOT NULL, body TEXT NOT NULL,
          response TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS outbox (
          id TEXT PRIMARY KEY, phone TEXT NOT NULL, body TEXT NOT NULL,
          status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
          next_attempt_at TEXT NOT NULL, provider_id TEXT, last_error TEXT,
          created_at TEXT NOT NULL, order_id TEXT REFERENCES orders(id)
        );
        -- Only an order explicitly linked to a signed inbound message can be
        -- delivered through the owner's verified WhatsApp account. Legacy and
        -- simulator outbox rows have no link and must remain local.
        CREATE TABLE IF NOT EXISTS verified_whatsapp_orders (
          order_id TEXT PRIMARY KEY REFERENCES orders(id),
          owner_id TEXT NOT NULL, phone_number_id TEXT NOT NULL,
          recipient TEXT NOT NULL, conversation_id TEXT NOT NULL,
          source_message_id TEXT NOT NULL, connection_fingerprint TEXT NOT NULL,
          created_at TEXT NOT NULL
        );
        -- Agent events are saved with the order transaction, then delivered
        -- separately to Mongo. This is distinct from the WhatsApp outbox.
        CREATE TABLE IF NOT EXISTS agent_event_outbox (
          event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL,
          aggregate_id TEXT NOT NULL, payload_json TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'PENDING',
          attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,
          next_attempt_at TEXT NOT NULL,
          created_at TEXT NOT NULL, delivered_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_outbox_pending ON outbox(status, next_attempt_at);
        CREATE INDEX IF NOT EXISTS idx_agent_events_pending ON agent_event_outbox(status, next_attempt_at, created_at);
        """)
        # Existing UC-4 ledgers predate product media. Migrate in place so an
        # owner's products, orders and existing 16-character IDs stay intact.
        columns = {row["name"] for row in db.execute("PRAGMA table_info(products)")}
        for column in ("image_file", "image_mime", "video_file", "video_mime"):
            if column not in columns:
                db.execute(f"ALTER TABLE products ADD COLUMN {column} TEXT")
        db.execute("INSERT OR IGNORE INTO product_ids(id) SELECT id FROM products")
        # Older orders have no immutable request snapshot. Keep their records
        # intact, using the old best-effort replay comparison for those rows.
        order_columns = {row["name"] for row in db.execute("PRAGMA table_info(orders)")}
        if "source_payload" not in order_columns:
            db.execute("ALTER TABLE orders ADD COLUMN source_payload TEXT")
        outbox_columns = {row["name"] for row in db.execute("PRAGMA table_info(outbox)")}
        if "order_id" not in outbox_columns:
            db.execute("ALTER TABLE outbox ADD COLUMN order_id TEXT REFERENCES orders(id)")
        # A process killed during a send can leave a lease behind. Its status is
        # unknown; an operator can inspect and retry it, avoiding an automatic duplicate.
        db.execute("UPDATE outbox SET status='UNCERTAIN', last_error='Interrupted while sending; review before retry' WHERE status='SENDING'")
