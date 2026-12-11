import secrets
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlmodel import col, select

from src.apps.tenants.models import ApiKey, Tenant
from src.apps.tenants.service import hash_key
from src.core.config import settings
from src.core.database import DbSessionDep

# Two schemes so Swagger's "Authorize" dialog shows a box for each.
_admin_bearer = HTTPBearer(scheme_name="AdminToken", auto_error=False)
_tenant_bearer = HTTPBearer(scheme_name="TenantApiKey", auto_error=False)

_UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Invalid or missing credentials",
    headers={"WWW-Authenticate": "Bearer"},
)


async def require_admin(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_admin_bearer)],
) -> None:
    """Allow the request only with the platform admin token."""
    expected = settings.admin_api_key.get_secret_value()
    if credentials is None or not secrets.compare_digest(
        credentials.credentials, expected
    ):
        raise _UNAUTHORIZED


async def current_tenant_id(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(_tenant_bearer)
    ],
    session: DbSessionDep,
) -> int:
    """Resolve the caller's API key to its tenant; 401 if unknown or revoked."""
    if credentials is None:
        raise _UNAUTHORIZED
    stmt = (
        select(ApiKey.tenant_id)
        .join(Tenant)
        .where(
            ApiKey.key_hash == hash_key(credentials.credentials),
            col(ApiKey.revoked_at).is_(None),
            col(Tenant.deactivated_at).is_(None),
        )
    )
    tenant_id = (await session.exec(stmt)).first()
    if tenant_id is None:
        raise _UNAUTHORIZED
    request.state.tenant_id = tenant_id  # rate limits count per tenant
    return tenant_id


CurrentTenantDep = Annotated[int, Depends(current_tenant_id)]
