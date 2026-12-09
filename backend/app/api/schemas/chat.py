"""Validated JSON contract for the Business Owner's UC-2 chat."""

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class OwnerChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = Field(default=None, min_length=1, max_length=100)
    review_agents: bool = False
    # Stable client token lets a timed-out chat action resume without sending
    # another customer reply or booking another order.
    client_request_id: str | None = Field(default=None, min_length=8, max_length=100,
                                          pattern=r"^[A-Za-z0-9_-]+$")

    @field_validator("message")
    @classmethod
    def nonempty_message(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Write a request before sending it.")
        return cleaned


class OwnerChatRenameRequest(BaseModel):
    title: str = Field(min_length=1, max_length=72)

    @field_validator("title")
    @classmethod
    def clean_title(cls, value: str) -> str:
        if any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError("Chat name cannot contain control characters")
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("Write a name for the chat")
        return cleaned


class AgentPendingReview(BaseModel):
    agent_code: Literal["inventory_logistics", "customer_commerce"]
    agent_label: str
    draft: str
    request: str


class OwnerChatResumeRequest(BaseModel):
    conversation_id: str = Field(min_length=1, max_length=100)
    decision: Literal["approve", "edit", "reject"]
    edited_text: str | None = Field(default=None, max_length=5000)
    agent_code: Literal["inventory_logistics", "customer_commerce"] | None = None

    @model_validator(mode="after")
    def edit_needs_text(self):
        if self.decision == "edit" and (not self.edited_text or not self.edited_text.strip()):
            raise ValueError("An edited draft is required for Edit")
        return self


class OwnerActionDecisionRequest(BaseModel):
    """Explicit business-action decision; separate from agent answer review."""

    decision: Literal["approve", "reject"]
    reason: str = Field(default="", max_length=500)


class OwnerChatResponse(BaseModel):
    conversation_id: str
    reply: str
    routed_agents: list[str] = Field(default_factory=list)
    needs_clarification: bool = False
    mode: str
    routing_seconds: float = Field(ge=0)
    agent_traces: dict = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    approval_request_id: str | None = None
    pending_review: AgentPendingReview | None = None
    customer_cases: list[dict] = Field(default_factory=list)
    customer_reply_target: str | None = None
    customer_reply_status: str | None = None
    displayed_risk_order_ids: list[str] = Field(default_factory=list)


class OwnerChatHistoryItem(BaseModel):
    request: str
    result: str
    routed_agents: list[str] = Field(default_factory=list)
    mode: str
    needs_clarification: bool = False
    warnings: list[str] = Field(default_factory=list)
    approval_request_id: str | None = None
    customer_cases: list[dict] = Field(default_factory=list)
    customer_reply_target: str | None = None
    customer_reply_status: str | None = None
    displayed_risk_order_ids: list[str] = Field(default_factory=list)
    created_at: str


class OwnerChatHistoryResponse(BaseModel):
    conversation_id: str
    messages: list[OwnerChatHistoryItem]
