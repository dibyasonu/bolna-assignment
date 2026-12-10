import hashlib
import secrets
from datetime import UTC, datetime
from typing import cast

from fastapi import HTTPException, status
from sqlalchemy.orm import selectinload
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession
from sqlmodel.sql.expression import SelectOfScalar

from src.apps.tenants.models import ApiKey, Tenant
from src.apps.tenants.schemas import ApiKeyCreated, ApiKeyOut, TenantCreated, TenantOut

KEY_PREFIX = "sk_"
PREFIX_LENGTH = 11  # "sk_" + 8 characters, enough to tell keys apart


def hash_key(raw_key: str) -> str:
    """SHA-256 of a raw key. Keys are random, so no salt or slow hash is needed."""
    return hashlib.sha256(raw_key.encode()).hexdigest()


async def _get_tenant(session: AsyncSession, tenant_id: int) -> Tenant:
    # populate_existing: reload even if cached, so keys and server defaults are fresh.
    tenant = await session.get(
        Tenant,
        tenant_id,
        options=[selectinload(Tenant.api_keys)],  # ty: ignore[invalid-argument-type]
        populate_existing=True,
    )
    if tenant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Tenant not found")
    return tenant


async def _issue_key(session: AsyncSession, tenant_id: int) -> ApiKeyCreated:
    """Create a key for the tenant; the raw value is returned once, never stored."""
    raw_key = KEY_PREFIX + secrets.token_urlsafe(32)
    api_key = ApiKey(
        tenant_id=tenant_id, key_hash=hash_key(raw_key), prefix=raw_key[:PREFIX_LENGTH]
    )
    session.add(api_key)
    await session.flush()
    await session.refresh(api_key)
    return ApiKeyCreated(**ApiKeyOut.model_validate(api_key).model_dump(), key=raw_key)


async def create_tenant(session: AsyncSession, name: str) -> TenantCreated:
    """Create a tenant together with its first API key."""
    tenant = Tenant(name=name)
    session.add(tenant)
    await session.flush()
    tenant_id = cast("int", tenant.id)  # assigned by the flush
    api_key = await _issue_key(session, tenant_id)
    tenant = await _get_tenant(session, tenant_id)  # reload with keys and defaults
    return TenantCreated(
        **TenantOut.model_validate(tenant).model_dump(), api_key=api_key
    )


def tenants_query() -> SelectOfScalar[Tenant]:
    """All tenants with their keys, oldest first."""
    return (
        select(Tenant)
        .options(selectinload(Tenant.api_keys))  # ty: ignore[invalid-argument-type]
        .order_by(col(Tenant.id))
    )


async def rename_tenant(session: AsyncSession, tenant_id: int, name: str) -> Tenant:
    """Change a tenant's name."""
    tenant = await _get_tenant(session, tenant_id)
    tenant.name = name
    await session.flush()
    return tenant


async def deactivate_tenant(session: AsyncSession, tenant_id: int) -> None:
    """Disable all of the tenant's keys at once; its usage history is kept."""
    tenant = await _get_tenant(session, tenant_id)
    if tenant.deactivated_at is None:
        tenant.deactivated_at = datetime.now(UTC)


async def add_api_key(session: AsyncSession, tenant_id: int) -> ApiKeyCreated:
    """Issue another key, e.g. to rotate: add new, switch clients, revoke old."""
    tenant = await _get_tenant(session, tenant_id)
    if tenant.deactivated_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Tenant is deactivated")
    return await _issue_key(session, tenant_id)


async def revoke_api_key(session: AsyncSession, tenant_id: int, key_id: int) -> None:
    """Stop a key from working. Revoking twice is a no-op."""
    api_key = await session.get(ApiKey, key_id)
    if api_key is None or api_key.tenant_id != tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "API key not found")
    if api_key.revoked_at is None:
        api_key.revoked_at = datetime.now(UTC)
