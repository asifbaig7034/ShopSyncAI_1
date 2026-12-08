"""Copy an existing SQLite ledger into an empty MongoDB ledger atomically.

The source opens read-only and remains a rollback copy. A durable migration
receipt makes restarts harmless. Two populated ledgers are never combined or
overwritten automatically.
"""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from backend.app.application.services.order_engine.mongo_ledger import mongo_transaction
from backend.app.core.config import get_settings
from backend.app.infrastructure.db.mongo import get_database


def migrate(source):
    source = Path(source).resolve()
    if not get_settings().mongodb_uri or not source.is_file():
        return 0
    database = get_database()
    if database.commerce_meta.find_one({"_id": "legacy-import"}):
        return 0
    original = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
    original.row_factory = sqlite3.Row
    try:
        original.execute("BEGIN")
        source_tables = {row[0] for row in original.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not any(original.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in ("orders", "products") if table in source_tables):
            return 0
        with mongo_transaction() as target:
            if target.database.commerce_meta.find_one({"_id": "legacy-import"}, session=target.session):
                return 0
            if any(target.original.values()):
                raise RuntimeError("Both ledgers contain records. No data was overwritten; reconcile them before migrating.")
            count = 0
            for table in target.tables:
                if table not in source_tables:
                    continue
                columns = {row["name"] for row in target.connection.execute(f"PRAGMA table_info({table})")}
                for row in original.execute(f"SELECT rowid,* FROM {table}"):
                    values = {name: row[name] for name in row.keys() if name in columns or name == "rowid"}
                    target.connection.execute(f"INSERT INTO {table}({','.join(values)}) VALUES({','.join('?' for _ in values)})", tuple(values.values()))
                    count += 1
            target.connection.execute("INSERT OR IGNORE INTO product_ids(id) SELECT id FROM products")
            target.database.commerce_meta.update_one({"_id": "legacy-import"}, {"$set": {
                "source": str(source), "rows": count, "completed_at": datetime.now(timezone.utc),
            }}, upsert=True, session=target.session)
            return count
    finally:
        original.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("data/shopsync-orders.sqlite3"))
    options = parser.parse_args()
    count = migrate(options.source)
    print(f"Legacy ledger: {count} rows migrated; source preserved." if count else "Legacy ledger: no migration needed.")
