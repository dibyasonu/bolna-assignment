from datetime import UTC, datetime
from typing import Any

from httpx import AsyncClient
from sqlmodel.ext.asyncio.session import AsyncSession

from tests.conftest import make_tenant_headers

USAGE = (
    "/v1/usage?metric=call_seconds&from=2026-12-01T00:00:00Z&to=2026-12-02T00:00:00Z"
)


def _bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


def _event(event_id: str, quantity: str) -> dict[str, Any]:
    return {
        "event_id": event_id,
        "metric": "call_seconds",
        "quantity": quantity,
        "occurred_at": datetime(2026, 12, 1, 10, tzinfo=UTC).isoformat(),
    }


async def test_admin_endpoints_need_the_admin_token(
    client: AsyncClient, tenant_headers: dict[str, str]
) -> None:
    """No token, a wrong token, or a tenant key: all 401."""
    for headers in ({}, _bearer("wrong"), tenant_headers):
        response = await client.get("/v1/admin/tenants", headers=headers)
        assert response.status_code == 401, headers


async def test_usage_endpoints_need_a_tenant_key(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """No key, an unknown key, or the admin token: all 401."""
    for headers in ({}, _bearer("sk_unknown"), admin_headers):
        response = await client.get(USAGE, headers=headers)
        assert response.status_code == 401, headers


async def test_create_list_rename_tenant(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """A new tenant's key works; listings show only key prefixes."""
    created = await client.post(
        "/v1/admin/tenants", json={"name": "acme"}, headers=admin_headers
    )
    assert created.status_code == 201, created.text
    body = created.json()
    key = body["api_key"]["key"]
    assert key.startswith("sk_")
    assert body["api_keys"][0]["prefix"] == key[:11]

    assert (await client.get(USAGE, headers=_bearer(key))).status_code == 200

    renamed = await client.patch(
        f"/v1/admin/tenants/{body['id']}",
        json={"name": "acme-2"},
        headers=admin_headers,
    )
    assert renamed.json()["name"] == "acme-2"

    listed = (await client.get("/v1/admin/tenants", headers=admin_headers)).json()
    assert [t["name"] for t in listed["items"]] == ["acme-2"]
    assert key not in str(listed)


async def test_rotate_revoke_and_deactivate(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    """Revoked keys and deactivated tenants get 401; other keys keep working."""
    body = (
        await client.post(
            "/v1/admin/tenants", json={"name": "acme"}, headers=admin_headers
        )
    ).json()
    tenant_id, old = body["id"], body["api_key"]

    new = (
        await client.post(
            f"/v1/admin/tenants/{tenant_id}/api-keys", headers=admin_headers
        )
    ).json()
    revoked = await client.delete(
        f"/v1/admin/tenants/{tenant_id}/api-keys/{old['id']}", headers=admin_headers
    )
    assert revoked.status_code == 204
    assert (await client.get(USAGE, headers=_bearer(old["key"]))).status_code == 401
    assert (await client.get(USAGE, headers=_bearer(new["key"]))).status_code == 200

    deleted = await client.delete(
        f"/v1/admin/tenants/{tenant_id}", headers=admin_headers
    )
    assert deleted.status_code == 204
    assert (await client.get(USAGE, headers=_bearer(new["key"]))).status_code == 401

    missing = await client.delete("/v1/admin/tenants/999999", headers=admin_headers)
    assert missing.status_code == 404


async def test_tenants_only_see_their_own_usage(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """Same event_id is fine across tenants, and totals never mix."""
    acme = await make_tenant_headers(db_session, "acme")
    globex = await make_tenant_headers(db_session, "globex")

    for headers, quantity in ((acme, "60"), (globex, "5")):
        response = await client.post(
            "/v1/events", json={"events": [_event("e1", quantity)]}, headers=headers
        )
        assert response.json() == {"accepted": 1, "duplicates": 0}

    acme_usage = (await client.get(USAGE, headers=acme)).json()
    assert acme_usage["buckets"][0]["total"] == "60.000000"

    globex_events = (await client.get("/v1/events", headers=globex)).json()["items"]
    assert [e["quantity"] for e in globex_events] == ["5.000000"]
