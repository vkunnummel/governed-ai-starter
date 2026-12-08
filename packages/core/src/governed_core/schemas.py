"""Strict Pydantic v2 request schemas for governed_core."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    """Base schema: rejects unknown fields and trims surrounding whitespace."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CreateGroupIn(Strict):
    group_name: str = Field(min_length=1, max_length=80)
    owner_username: str = Field(min_length=2, max_length=40, pattern=r"^[a-zA-Z0-9._-]+$")
    owner_display_name: str = Field(min_length=1, max_length=80)
    passphrase: str = Field(min_length=8, max_length=128)


class LoginIn(Strict):
    group_id: str = Field(min_length=1, max_length=64)
    username: str = Field(min_length=2, max_length=40)
    passphrase: str = Field(min_length=1, max_length=128)


class AddMemberIn(Strict):
    username: str = Field(min_length=2, max_length=40, pattern=r"^[a-zA-Z0-9._-]+$")
    display_name: str = Field(min_length=1, max_length=80)
    role: str = Field(min_length=1, max_length=32)
    passphrase: str | None = Field(default=None, min_length=8, max_length=128)


class UpdateSettingsIn(Strict):
    switches: dict[str, bool]


class UpdateAIConsentIn(Strict):
    scope: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    granted: bool
    allow_non_regional: bool = False
    policy_version: str = Field(default="1", min_length=1, max_length=32)


class ConfirmPassphraseIn(Strict):
    passphrase: str = Field(min_length=1, max_length=128)
