"""Do not acknowledge live WhatsApp messages into a disposable database."""

import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import get_settings
from backend.app.main import create_app


def test_live_server_requires_persistent_mongo(monkeypatch):
    monkeypatch.setenv("WHATSAPP_LIVE_ENABLED", "true")
    monkeypatch.setenv("MONGODB_URI", "")
    get_settings.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="durable MONGODB_URI"):
            with TestClient(create_app()):
                pass
    finally:
        get_settings.cache_clear()
