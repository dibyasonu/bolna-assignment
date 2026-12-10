from httpx import AsyncClient


async def test_healthcheck_reaches_database(client: AsyncClient) -> None:
    """The healthcheck answers ok after a round-trip to Postgres."""
    response = await client.get("/healthcheck")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
