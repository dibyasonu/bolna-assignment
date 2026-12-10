from datetime import datetime

from sqlalchemy import BigInteger, DateTime, func
from sqlmodel import Field, Relationship, SQLModel


class Tenant(SQLModel, table=True):
    """A customer account. Every usage event belongs to exactly one tenant."""

    __tablename__ = "tenants"

    id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    name: str = Field(max_length=128)
    created_at: datetime | None = Field(
        default=None,
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": func.now(), "nullable": False},
    )
    # Set instead of deleting: keys stop working, usage history is kept.
    deactivated_at: datetime | None = Field(
        default=None, sa_type=DateTime(timezone=True)
    )

    api_keys: list["ApiKey"] = Relationship(back_populates="tenant")


class ApiKey(SQLModel, table=True):
    """A secret a tenant sends as a bearer token. Only its SHA-256 is stored."""

    __tablename__ = "api_keys"

    id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    tenant_id: int = Field(foreign_key="tenants.id", index=True, sa_type=BigInteger)
    key_hash: str = Field(max_length=64, unique=True)
    # First characters of the raw key, so a tenant can tell its keys apart.
    prefix: str = Field(max_length=16)
    created_at: datetime | None = Field(
        default=None,
        sa_type=DateTime(timezone=True),
        sa_column_kwargs={"server_default": func.now(), "nullable": False},
    )
    revoked_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))

    tenant: Tenant | None = Relationship(back_populates="api_keys")
