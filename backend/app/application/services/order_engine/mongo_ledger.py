"""MongoDB-authoritative commerce ledger for the single-brand pilot.

Each table is a MongoDB collection containing ordinary field-addressable
documents. Existing UC-4 SQL queries and constraints run on an ephemeral
in-memory projection; no SQLite ledger is written in this mode. A MongoDB
snapshot transaction and a shared write fence serialize ledger mutations.
Only changed documents are flushed, atomically with inventory, sales, audit
and outbox rows. This preserves the established order state machine.

The projection deliberately targets the SRS pilot size, rather than loading
unbounded commerce histories. Larger deployments should replace the query
projection with native paginated repositories behind the same boundary.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from threading import Lock
from time import monotonic, sleep

from pymongo import DeleteOne, ReplaceOne
from pymongo.errors import PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from ....infrastructure.db.mongo import get_database

_initialized = set()
_initialization_lock = Lock()
MAX_ROWS = 50_000


def _key(values):
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def _projection():
    from .db import initialize_connection
    connection = sqlite3.connect(":memory:", isolation_level=None)
    connection.row_factory = sqlite3.Row
    initialize_connection(connection)
    return connection


def _tables(connection):
    return [row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid")]


def initialize_mongo():
    database = get_database()
    identity = (database.client.address, database.name)
    with _initialization_lock:
        if identity in _initialized:
            return
        # Do not silently use a standalone Mongo server that cannot guarantee
        # an atomic order/stock/sale commit.
        if not database.client.admin.command("hello").get("setName"):
            raise RuntimeError("Commerce requires a MongoDB replica set. Run Start-ShopSync.ps1.")
        connection = _projection()
        try:
            for table in _tables(connection):
                collection = database["commerce_" + table]
                collection.create_index("_sequence")
                # Mirror all established unique constraints in the durable
                # store, including source keys, movement and finance effects.
                for index in connection.execute(f"PRAGMA index_list({table})"):
                    if index["unique"]:
                        fields = [row["name"] for row in connection.execute(f"PRAGMA index_info('{index['name']}')")]
                        collection.create_index([(field, 1) for field in fields], unique=True)
            database.commerce_meta.update_one({"_id": "write-fence"}, {"$setOnInsert": {"version": 0}}, upsert=True)
        finally:
            connection.close()
        _initialized.add(identity)


class MongoLedgerConnection:
    def __init__(self, *, writable):
        initialize_mongo()
        self.database = get_database()
        self.connection = _projection()
        self.writable = writable
        self.session = self.database.client.start_session()
        self.closed = False
        self.original = {}
        self.tables = _tables(self.connection)
        self._begin()
        try:
            count = 0
            # Enforce foreign keys for business operations after restoring
            # the snapshot; the Mongo commit itself preserves all tables.
            self.connection.execute("PRAGMA foreign_keys=OFF")
            for table in self.tables:
                rows = list(self.database["commerce_" + table].find({}, session=self.session).sort("_sequence", 1))
                count += len(rows)
                if count > MAX_ROWS:
                    raise RuntimeError("Pilot commerce ledger capacity reached; archive before adding more records.")
                self.original[table] = {row["_id"]: row for row in rows}
                for row in rows:
                    values = {key: value for key, value in row.items() if key not in ("_id", "_sequence")}
                    columns = ",".join(values)
                    placeholders = ",".join("?" for _ in values)
                    self.connection.execute(f"INSERT INTO {table}(rowid,{columns}) VALUES(?,{placeholders})",
                                            (row["_sequence"], *values.values()))
            self.connection.execute("PRAGMA foreign_keys=ON")
            if not writable:
                self.session.abort_transaction()
                self.session.end_session()
                self.session = None
            self.connection.execute("BEGIN IMMEDIATE")
        except Exception:
            self.close()
            raise

    def _begin(self):
        deadline = monotonic() + 10
        while True:
            self.session.start_transaction(read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"))
            if not self.writable:
                return
            try:
                # The first write forces concurrent workers to acquire a
                # fresh snapshot before executing any business operation.
                self.database.commerce_meta.update_one({"_id": "write-fence"}, {"$inc": {"version": 1}}, session=self.session)
                return
            except PyMongoError as error:
                self.session.abort_transaction()
                if not error.has_error_label("TransientTransactionError") or monotonic() >= deadline:
                    self.session.end_session()
                    self.connection.close()
                    raise
                sleep(0.02)

    def execute(self, sql, parameters=()):
        if not self.writable and sql.lstrip().split(None, 1)[0].upper() not in ("SELECT", "PRAGMA", "WITH"):
            raise RuntimeError("Commerce writes require a transaction")
        return self.connection.execute(sql, parameters)

    def __enter__(self):
        return self

    def __exit__(self, *_exception):
        self.close()

    def commit(self):
        if not self.writable:
            return
        for table in self.tables:
            fields = list(self.connection.execute(f"PRAGMA table_info({table})"))
            primary = [row["name"] for row in sorted(fields, key=lambda row: row["pk"]) if row["pk"]]
            current = {}
            for row in self.connection.execute(f"SELECT rowid AS _sequence,* FROM {table}"):
                doc = dict(row)
                doc["_id"] = _key([doc[field] for field in primary])
                current[doc["_id"]] = doc
            previous = self.original[table]
            operations = [DeleteOne({"_id": key}) for key in previous.keys() - current.keys()]
            operations.extend(ReplaceOne({"_id": key}, doc, upsert=True)
                              for key, doc in current.items() if previous.get(key) != doc)
            if operations:
                self.database["commerce_" + table].bulk_write(operations, ordered=True, session=self.session)
        # Commit retries are safe; business operations themselves are never
        # replayed here (they may include writing a media file).
        deadline = monotonic() + 15
        while True:
            try:
                self.session.commit_transaction()
                break
            except PyMongoError as error:
                if not error.has_error_label("UnknownTransactionCommitResult") or monotonic() >= deadline:
                    raise
        self.connection.commit()

    def rollback(self):
        self.connection.rollback()
        if self.session is not None and self.session.in_transaction:
            self.session.abort_transaction()

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.rollback()
        finally:
            if self.session is not None:
                self.session.end_session()
            self.connection.close()


@contextmanager
def mongo_transaction():
    connection = MongoLedgerConnection(writable=True)
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
