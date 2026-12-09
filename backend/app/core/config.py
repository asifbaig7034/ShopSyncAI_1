"""Server-side configuration. No provider token is placed in the React bundle."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(Path(__file__).resolve().parents[3] / ".env", Path(__file__).resolve().parents[2] / ".env"), env_file_encoding="utf-8", extra="ignore")

    demo_mode: bool = True
    shopsync_demo_owner_token: str = ""
    mongodb_uri: str | None = None
    mongodb_db: str = "shopsync_ai"
    frontend_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    llm_provider: Literal["groq"] = "groq"
    groq_api_key: SecretStr = SecretStr("")
    groq_model: str = "openai/gpt-oss-20b"
    groq_timeout_seconds: float = Field(default=60.0, gt=0, le=300)
    agentic_enabled: bool = True
    agent_customer_budget_seconds: float = Field(default=9.0, ge=1.0, le=9.0)
    customer_intent_timeout_seconds: float = Field(default=8.0, ge=0.5, le=8.0)
    agent_routing_budget_seconds: float = Field(default=5.0, ge=1.0, le=10.0)
    agent_owner_budget_seconds: float = Field(default=35.0, ge=1.0, le=60.0)
    # External LangSmith traces are optional. The owner graph hides run inputs,
    # outputs and metadata so tracing never needs raw customer/order data.
    langsmith_tracing: bool = False
    langsmith_api_key: SecretStr = SecretStr("")
    langsmith_project: str = "shopsync-uc2"
    # Optional account recovery email. Leave the host empty until an SMTP
    # server (for example local Mailpit) is available.
    smtp_host: str = ""
    smtp_port: int = Field(default=1025, ge=1, le=65535)
    smtp_from: str = "shopsync@localhost"
    smtp_starttls: bool = False
    smtp_ssl: bool = False
    smtp_username: str = ""
    smtp_password: str = ""
    # Keep this key in a private .env and reuse it after restarts. A missing or
    # invalid key blocks connection writes; GET/DELETE remain available.
    integration_encryption_key: SecretStr = SecretStr("")
    meta_graph_version: str = Field(default="v26.0", pattern=r"^v[0-9]{1,3}\.[0-9]{1,2}$")
    meta_access_token: SecretStr = SecretStr("")
    tcs_client_key: SecretStr = SecretStr("")
    tcs_username: str = ""
    tcs_password: SecretStr = SecretStr("")
    tcs_cost_center_code: str = ""
    tcs_origin_city: str = ""
    whatsapp_waba_id: str = ""
    whatsapp_phone_number_id: str = ""

    # UC-3 live messaging is opt-in. Verify incoming Meta signatures and the
    # configured number before any inbound message reaches the owner inbox.
    whatsapp_live_enabled: bool = False
    whatsapp_verify_token: SecretStr = SecretStr("")
    whatsapp_app_secret: SecretStr = SecretStr("")
    # An approved utility template and explicit customer opt-in are required
    # before a website-originated order can prompt WhatsApp outside 24 hours.
    # The blank template name disables that optional outbound flow.
    whatsapp_order_template_name: str = Field(default="", pattern=r"^$|^[a-z0-9_]{1,512}$")
    whatsapp_order_template_language: str = Field(default="en_US", pattern=r"^[a-z]{2,3}(?:_[A-Z]{2})?$")
    # Safepay is explicitly sandbox-only. Production credentials are never
    # accepted and no live checkout URL is constructed by this application.
    safepay_sandbox_enabled: bool = False
    safepay_sandbox_api_key: SecretStr = SecretStr("")
    safepay_sandbox_secret_key: SecretStr = SecretStr("")
    safepay_sandbox_webhook_secret: SecretStr = SecretStr("")
    safepay_sandbox_return_url: str = "http://127.0.0.1:8000/api/integrations/safepay/return"
    safepay_sandbox_cancel_url: str = "http://127.0.0.1:8000/api/integrations/safepay/cancel"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cache configuration per process; tests can clear this cache after env changes."""
    return Settings()
