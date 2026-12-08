"""UC-1 owner account requests and public responses."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StrictBool, field_validator, model_validator


class OwnerSignup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=80)
    email: EmailStr
    business_name: str = Field(min_length=2, max_length=120)
    password: str = Field(min_length=12, max_length=128)

    @field_validator("name", "business_name")
    @classmethod
    def nonempty_name(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Enter at least two visible characters.")
        return cleaned


class OwnerLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class PasswordResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr


class PasswordResetConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    code: str = Field(min_length=32, max_length=128)
    password: str = Field(min_length=12, max_length=128)


class OwnerInfo(BaseModel):
    id: str
    name: str
    email: str
    business_name: str
    role: str


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    owner: OwnerInfo


class BusinessProfileSettings(BaseModel):
    name: str
    contact: str = ""
    currency: str = "PKR"
    language: Literal["English", "Urdu", "Roman Urdu"] = "English"
    # Owner-authored delivery policy is the sole source for customer answers.
    delivery_options: str = ""


class AgentSettings(BaseModel):
    customer_commerce: StrictBool = False
    inventory_logistics: StrictBool = False


class ThresholdSettings(BaseModel):
    low_stock: int = Field(default=5, ge=1, le=1000, strict=True)
    high_risk_score: int = Field(default=50, ge=1, le=100, strict=True)


class ApprovalRules(BaseModel):
    review_all_orders: StrictBool = False


class ReturnPolicy(BaseModel):
    return_days: int = Field(default=14, ge=1, le=90, strict=True)


class OwnerSettingsResponse(BaseModel):
    business_profile: BusinessProfileSettings
    agent_settings: AgentSettings
    thresholds: ThresholdSettings
    approval_rules: ApprovalRules
    return_policy: ReturnPolicy


class BusinessProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=2, max_length=120)
    contact: str | None = Field(default=None, max_length=100)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    language: Literal["English", "Urdu", "Roman Urdu"] | None = None
    delivery_options: str | None = Field(default=None, max_length=500)

    @field_validator("name", "contact", "delivery_options", mode="before")
    @classmethod
    def normalize_text(cls, value):
        if not isinstance(value, str):
            return value
        return value.strip()

    @field_validator("currency", mode="before")
    @classmethod
    def normalize_currency(cls, value):
        return value.strip().upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def nonempty_partial_update(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Provide a non-null business profile field to update.")
        return self


class AgentSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_commerce: StrictBool | None = None
    inventory_logistics: StrictBool | None = None

    @model_validator(mode="after")
    def nonempty_partial_update(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Provide a non-null agent switch to update.")
        return self


class ThresholdSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    low_stock: int | None = Field(default=None, ge=1, le=1000, strict=True)
    high_risk_score: int | None = Field(default=None, ge=1, le=100, strict=True)

    @model_validator(mode="after")
    def nonempty_partial_update(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Provide a non-null threshold to update.")
        return self


class ApprovalRulesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_all_orders: StrictBool | None = None

    @model_validator(mode="after")
    def nonempty_partial_update(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Provide a non-null approval rule to update.")
        return self


class ReturnPolicyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    return_days: int | None = Field(default=None, ge=1, le=90, strict=True)

    @model_validator(mode="after")
    def nonempty_partial_update(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Provide a non-null return policy to update.")
        return self


class OwnerSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    business_profile: BusinessProfileUpdate | None = None
    agent_settings: AgentSettingsUpdate | None = None
    thresholds: ThresholdSettingsUpdate | None = None
    approval_rules: ApprovalRulesUpdate | None = None
    return_policy: ReturnPolicyUpdate | None = None

    @model_validator(mode="after")
    def nonempty_partial_update(self):
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Provide profile fields, agent switches, thresholds, approval rules or return policy to update.")
        return self
