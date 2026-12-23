"""Pydantic v2 schemas for authentication, user profiles, and evaluation tokens."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.schemas.dataset import KnownAllergen

DietPreference = Literal["veg", "jain", "eggetarian", "nonveg"]


def _normalize_allergens_list(value: object) -> object:
    """Normalize allergen strings to lowercase and deduplicate while preserving list rejection."""
    if value is None:
        return None
    if isinstance(value, list):
        cleaned = [str(item).strip().lower() for item in value]
        return sorted(set(cleaned))
    return value


def _normalize_email(value: str) -> str:
    return value.strip().lower()


class SignupRequest(BaseModel):
    """Request payload for creating a new user account and profile."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    name: str = Field(..., min_length=1, max_length=120)
    address: str = Field(default="", max_length=500)
    city: str = Field(default="", max_length=64)
    diet: DietPreference = "veg"
    allergens: list[KnownAllergen] = Field(default_factory=list)
    default_budget: float = Field(default=500.0, gt=0, le=1_000_000)

    @field_validator("email", mode="after")
    @classmethod
    def lowercase_email(cls, value: str) -> str:
        return _normalize_email(value)

    @field_validator("allergens", mode="before")
    @classmethod
    def normalize_allergens(cls, value: object) -> object:
        return _normalize_allergens_list(value)


class LoginRequest(BaseModel):
    """Request payload for email/password login."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)

    @field_validator("email", mode="after")
    @classmethod
    def lowercase_email(cls, value: str) -> str:
        return _normalize_email(value)


class ProfileUpdateRequest(BaseModel):
    """Partial update payload for the authenticated user's profile."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=120)
    address: str | None = Field(default=None, max_length=500)
    city: str | None = Field(default=None, max_length=64)
    diet: DietPreference | None = None
    allergens: list[KnownAllergen] | None = None
    default_budget: float | None = Field(default=None, gt=0, le=1_000_000)
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lng: float | None = Field(default=None, ge=-180.0, le=180.0)

    @field_validator("allergens", mode="before")
    @classmethod
    def normalize_allergens(cls, value: object) -> object:
        return _normalize_allergens_list(value)


class ProfileResponse(BaseModel):
    """Public profile representation returned by authenticated endpoints."""

    name: str
    city: str
    address: str
    diet: DietPreference
    allergens: list[KnownAllergen]
    default_budget: float
    lat: float | None
    lng: float | None
    updated_at: datetime


class UserResponse(BaseModel):
    """Public user + profile representation. Never exposes password_hash."""

    id: str
    email: str
    is_eval_user: bool
    created_at: datetime
    profile: ProfileResponse


class AuthTokenResponse(BaseModel):
    """Response returned on successful signup or login."""

    token: str
    token_type: Literal["bearer"] = "bearer"
    user: UserResponse


class EvalTokenRequest(BaseModel):
    """Exact challenge contract for POST /api/eval/token."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    diet: DietPreference
    allergens: list[KnownAllergen] = Field(default_factory=list)
    city: str = Field(..., min_length=1, max_length=64)
    budget: float = Field(..., gt=0, le=1_000_000)

    @field_validator("allergens", mode="before")
    @classmethod
    def normalize_allergens(cls, value: object) -> object:
        return _normalize_allergens_list(value)


class EvalTokenResponse(BaseModel):
    """Response for POST /api/eval/token containing the usable Bearer token."""

    token: str
    token_type: Literal["bearer"] = "bearer"
    user_id: str
