from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class TenantIn(BaseModel):
    """Name for a new or renamed tenant."""

    name: str = Field(min_length=1, max_length=128)


class ApiKeyOut(BaseModel):
    """An API key as listed: never the key itself, only its prefix."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    prefix: str
    created_at: datetime
    revoked_at: datetime | None


class ApiKeyCreated(ApiKeyOut):
    """A new API key. `key` is shown only in this response; store it now."""

    key: str


class TenantOut(BaseModel):
    """A tenant with all its API keys."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    created_at: datetime
    deactivated_at: datetime | None
    api_keys: list[ApiKeyOut]


class TenantCreated(TenantOut):
    """A new tenant plus its first API key, whose raw value is shown only once."""

    api_key: ApiKeyCreated


class CurrentTenant(BaseModel):
    """The tenant an API key belongs to."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
