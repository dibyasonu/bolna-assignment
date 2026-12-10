from fastapi import APIRouter, Depends, status
from fastapi_pagination import LimitOffsetPage
from fastapi_pagination.ext.sqlmodel import apaginate

from src.apps.tenants import service
from src.apps.tenants.dependencies import require_admin
from src.apps.tenants.schemas import ApiKeyCreated, TenantCreated, TenantIn, TenantOut
from src.core.database import DbSessionDep

# Mounted under /v1/admin. Every route needs the platform admin token.
router = APIRouter(
    prefix="/tenants", tags=["admin"], dependencies=[Depends(require_admin)]
)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_tenant(body: TenantIn, session: DbSessionDep) -> TenantCreated:
    """Create a tenant. The response holds its first API key: shown only once."""
    return await service.create_tenant(session, body.name)


@router.get("")
async def list_tenants(session: DbSessionDep) -> LimitOffsetPage[TenantOut]:
    """All tenants with their API keys (prefixes only, never the keys)."""
    return await apaginate(session, service.tenants_query())


@router.patch("/{tenant_id}")
async def rename_tenant(
    tenant_id: int, body: TenantIn, session: DbSessionDep
) -> TenantOut:
    """Rename a tenant."""
    tenant = await service.rename_tenant(session, tenant_id, body.name)
    return TenantOut.model_validate(tenant)


@router.delete("/{tenant_id}", status_code=status.HTTP_204_NO_CONTENT)
async def deactivate_tenant(tenant_id: int, session: DbSessionDep) -> None:
    """Deactivate a tenant: its keys stop working, its usage data is kept."""
    await service.deactivate_tenant(session, tenant_id)


@router.post("/{tenant_id}/api-keys", status_code=status.HTTP_201_CREATED)
async def add_api_key(tenant_id: int, session: DbSessionDep) -> ApiKeyCreated:
    """Issue another API key for the tenant. The key is shown only once."""
    return await service.add_api_key(session, tenant_id)


@router.delete("/{tenant_id}/api-keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_api_key(tenant_id: int, key_id: int, session: DbSessionDep) -> None:
    """Revoke an API key; requests using it get 401 from now on."""
    await service.revoke_api_key(session, tenant_id, key_id)
