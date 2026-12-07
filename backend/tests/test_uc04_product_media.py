"""Owner product media stays scoped to a durable, unique catalogue ID."""

from __future__ import annotations

import base64
import sqlite3

from backend.app.application.services.order_engine import db as ledger
from backend.app.application.services.order_engine import service


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScL/nwAAAABJRU5ErkJggg=="
)
MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2\x00\x00\x00\x08mdat"


def _owner(client):
    response = client.post("/api/account/signup", json={
        "name": "Shop owner", "business_name": "ShopSync",
        "email": "product-media-owner@example.com", "password": "private-password-123",
    })
    assert response.status_code == 201, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def _product(client, headers, **overrides):
    response = client.post("/api/products", headers=headers, json={
        "name": "Test shirt", "price_cents": 120000, "stock_qty": 4, **overrides,
    })
    assert response.status_code == 201, response.text
    return response.json()


def test_product_id_and_sku_are_auto_generated_and_never_reused_on_collision(demo, monkeypatch):
    client, _db, _, _headers = demo
    owner = _owner(client)
    first = _product(client, owner)
    assert len(first["id"]) == 32 and first["sku"].startswith("P")
    assert first["id"] != first["sku"]
    new_id = "F" * 32
    issued = iter([first["id"], new_id])
    monkeypatch.setattr(service, "product_uid", lambda: next(issued))
    second = _product(client, owner)
    assert second["id"] == new_id and second["sku"] != first["sku"]
    assert client.post("/api/products", headers=owner, json={
        "sku": first["sku"], "name": "duplicate", "price_cents": 1, "stock_qty": 1,
    }).status_code == 409
    assert {row["id"] for row in client.get("/api/products", headers=owner).json()} == {
        first["id"], second["id"],
    }
    with ledger.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM product_ids").fetchone()[0] >= 2


def test_media_upload_only_by_owner_serves_active_catalog_and_video_ranges(demo):
    client, _db, _, _headers = demo
    owner = _owner(client)
    product = _product(client, owner)
    image_path = f"/api/products/{product['id']}/media/image"
    video_path = f"/api/products/{product['id']}/media/video"
    assert client.get(image_path).status_code == 404
    assert client.post(image_path, content=PNG, headers={"Content-Type": "image/png"}).status_code == 401
    assert client.post(image_path, content=b"<svg onload=alert(1)>", headers={
        **owner, "Content-Type": "image/svg+xml",
    }).status_code == 415
    assert client.post(image_path, content=b"<html>fake</html>", headers={
        **owner, "Content-Type": "image/png",
    }).status_code == 415
    upload = client.post(image_path, content=PNG, headers={**owner, "Content-Type": "image/png"})
    assert upload.status_code == 200, upload.text
    assert upload.json()["image_url"] == image_path
    assert upload.json()["video_url"] is None
    assert "image_file" not in upload.text
    video = client.post(video_path, content=MP4, headers={**owner, "Content-Type": "video/mp4"})
    assert video.status_code == 200, video.text
    assert video.json()["video_url"] == video_path
    public = client.get("/api/storefront").json()["products"][0]
    assert public["image_url"] == image_path and public["video_url"] == video_path
    assert "image_file" not in str(public) and "video_file" not in str(public)
    image = client.get(image_path)
    assert image.status_code == 200 and image.content == PNG
    assert image.headers["content-type"].startswith("image/png")
    assert image.headers["x-content-type-options"] == "nosniff"
    assert image.headers["cache-control"] == "no-store"
    partial = client.get(video_path, headers={"Range": "bytes=4-7"})
    assert partial.status_code == 206 and partial.content == b"ftyp"
    assert partial.headers["content-range"] == f"bytes 4-7/{len(MP4)}"
    assert client.get(video_path, headers={"Range": "bytes=900-999"}).status_code == 416
    assert client.get(video_path, headers={"Range": "bytes=" + "9" * 4400 + "-"}).status_code == 416
    assert client.get(f"/api/products/{'A' * 32}/media/image").status_code == 404
    with ledger.transaction() as conn:
        conn.execute("UPDATE products SET active=0 WHERE id=?", (product["id"],))
    assert client.get(image_path).status_code == 404
    assert client.get("/api/storefront").json()["products"] == []


def test_oversized_media_rejected_without_replacing_previous_file(demo):
    client, _db, _, _headers = demo
    owner = _owner(client)
    product = _product(client, owner)
    path = f"/api/products/{product['id']}/media/image"
    assert client.post(path, content=PNG, headers={**owner, "Content-Type": "image/png"}).status_code == 200
    assert client.post(path, content=PNG + b"z" * (5 * 1024 * 1024), headers={
        **owner, "Content-Type": "image/png",
    }).status_code == 413
    assert client.get(path).content == PNG


def test_old_sqlite_catalog_migrates_in_place_and_reserves_previous_ids(monkeypatch, tmp_path):
    old_path = tmp_path / "old-orders.sqlite3"
    with sqlite3.connect(old_path) as conn:
        conn.execute("CREATE TABLE products(id TEXT PRIMARY KEY,sku TEXT NOT NULL UNIQUE,name TEXT NOT NULL,"
                     "price_cents INTEGER NOT NULL,stock_qty INTEGER NOT NULL,active INTEGER NOT NULL DEFAULT 1)")
        conn.execute("INSERT INTO products VALUES ('ABCDABCDABCDABCD','OLD-1','Saved product',500,2,1)")
    monkeypatch.setenv("SHOPSYNC_DB", str(old_path))
    ledger.initialize()
    ledger.initialize()
    with ledger.connect() as conn:
        product = conn.execute("SELECT * FROM products WHERE id='ABCDABCDABCDABCD'").fetchone()
        assert product["name"] == "Saved product" and product["image_file"] is None
        assert product["video_file"] is None
        assert conn.execute("SELECT id FROM product_ids WHERE id=?", (product["id"],)).fetchone() is not None
