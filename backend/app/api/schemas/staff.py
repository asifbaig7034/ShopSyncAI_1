"""Small, explicitly limited UC-1 staff account contracts."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


Permission = Literal["inventory", "orders"]


class InviteStaff(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    permissions: list[Permission] = Field(min_length=1, max_length=2)

    @field_validator("permissions")
    @classmethod
    def distinct_permissions(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("Choose each permission only once.")
        return value


class StaffSignup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    invite_code: str = Field(min_length=32, max_length=256)
    name: str = Field(min_length=2, max_length=80)
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)

    @field_validator("name")
    @classmethod
    def nonempty_name(cls, value: str) -> str:
        name = value.strip()
        if len(name) < 2:
            raise ValueError("Enter a name of at least two characters.")
        return name


class StaffLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class StaffResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr


class StaffResetConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailStr
    code: str = Field(min_length=32, max_length=128)
    password: str = Field(min_length=12, max_length=128)
