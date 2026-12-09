"""ShopSync AI application and real UC-4 to UC-2 event coordination."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pymongo.errors import PyMongoError

from .api.routes.demo_events import router as demo_events_router
from .api.routes.agent_events import router as agent_events_router
from .api.routes.account import router as account_router
from .api.routes.staff import router as staff_router
from .api.routes.setup_connections import router as setup_connections_router
from .api.routes.setup_connections import router as setup_connections_router
from .api.routes.integrations import router as integrations_router
from .api.routes.whapi_integrations import router as whapi_integrations_router
from .api.routes.owner_chat import router as owner_chat_router
from .api.routes.owner_chat_product import router as owner_chat_product_router
from .api.routes.conversations import router as conversations_router
from .api.routes.customer_complaints import router as customer_complaints_router
from .api.routes.customer_privacy import router as customer_privacy_router
from .api.routes.storefront import router as storefront_router
from .api.routes.whatsapp_webhook import router as whatsapp_webhook_router
from .api.routes.whapi_webhook import router as whapi_webhook_router
from .api.routes.safepay_webhook import router as safepay_webhook_router
from .api.routes.products import router as products_router
from .api.routes.orders import router as orders_router
from .api.routes.courier import router as courier_router
from .core.config import get_settings
from .application.events.order_bridge import drain_order_events
from .application.services.whatsapp_delivery import process_pending_messages
from .infrastructure.db.mongo import get_database


logger = logging.getLogger(__name__)


async def _coordinate_real_orders() -> None:
    """Retry committed SQLite events without blocking order writes or requests."""
    while True:
        try:
            await asyncio.to_thread(drain_order_events, get_database())
        except Exception as exc:
            logger.warning("Agent event poll deferred: %s", type(exc).__name__)
        await asyncio.sleep(2)


async def _deliver_whatsapp_messages() -> None:
    """Drain the durable UC-3 outbox outside webhook and owner HTTP requests."""
    while True:
        try:
            await asyncio.to_thread(process_pending_messages, get_database(), get_settings())
        except Exception as exc:
            logger.warning("WhatsApp delivery poll deferred: %s", type(exc).__name__)
        await asyncio.sleep(1)


def create_app(database: Any = None) -> FastAPI:
    """Allow a test database to be injected without changing the deployed route."""
    @asynccontextmanager
    async def lifespan(_application: FastAPI):
        settings = get_settings()
        if database is None and settings.whatsapp_live_enabled and not settings.mongodb_uri:
            raise RuntimeError("A durable MONGODB_URI is required for live WhatsApp messaging.")
        # Injected test databases have no background worker; tests call the
        # bridge explicitly against their disposable SQLite/Mongo fixtures.
        poller = asyncio.create_task(_coordinate_real_orders()) if database is None else None
        # A verified Whapi channel can be connected after startup and drains
        # its own outbox even if Meta's live flag is switched off. Without a
        # durable MongoDB URI neither provider may send in production.
        sender = (asyncio.create_task(_deliver_whatsapp_messages())
                  if database is None and settings.mongodb_uri else None)
        try:
            yield
        finally:
            for worker in (sender, poller):
                if worker is not None:
                    worker.cancel()
                    with suppress(asyncio.CancelledError):
                        await worker

    application = FastAPI(title="ShopSync AI", version="0.1.0", lifespan=lifespan)
    application.state.database = database
    @application.exception_handler(PyMongoError)
    async def database_unavailable(_request, _error):
        return JSONResponse(status_code=503, content={"detail": "The database is temporarily unavailable. Saved records are preserved. Retry this same request when it is ready."})
    application.add_middleware(
        CORSMiddleware,
        allow_origins=get_settings().frontend_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
    application.include_router(account_router)
    application.include_router(staff_router)
    application.include_router(setup_connections_router)
    application.include_router(setup_connections_router)
    application.include_router(integrations_router)
    application.include_router(whapi_integrations_router)
    application.include_router(owner_chat_router)
    application.include_router(owner_chat_product_router)
    application.include_router(demo_events_router)
    application.include_router(agent_events_router)
    application.include_router(products_router)
    application.include_router(orders_router)
    application.include_router(courier_router)
    application.include_router(conversations_router)
    application.include_router(customer_complaints_router)
    application.include_router(customer_privacy_router)
    application.include_router(storefront_router)
    application.include_router(whatsapp_webhook_router)
    application.include_router(whapi_webhook_router)
    application.include_router(safepay_webhook_router)

    @application.get("/api/health", tags=["System"])
    def health() -> dict:
        return {"status": "ok", "local_demo": get_settings().demo_mode}

    return application


app = create_app()
