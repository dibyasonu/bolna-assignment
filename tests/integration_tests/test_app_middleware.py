from httpx import ASGITransport, AsyncClient

from src.main import app


async def test_request_id_is_echoed(client: AsyncClient) -> None:
    """An incoming x-request-id is reused and returned on the response."""
    response = await client.get("/healthcheck", headers={"x-request-id": "abc-123"})

    assert response.headers["x-request-id"] == "abc-123"


async def test_unhandled_error_returns_generic_500() -> None:
    """Unexpected errors become a JSON 500 without leaking the exception."""

    @app.get("/_boom")
    async def boom() -> None:
        msg = "secret internals"
        raise RuntimeError(msg)

    try:
        # raise_app_exceptions=False: Starlette re-raises after sending the 500.
        transport = ASGITransport(app=app, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            response = await ac.get("/_boom")
    finally:
        app.router.routes.pop()

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert "secret" not in response.text
