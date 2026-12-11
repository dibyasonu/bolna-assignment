from collections.abc import AsyncGenerator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from src.apps.tenants.service import create_tenant
from src.apps.usage.models import TIMESCALE_SETUP
from src.core import rate_limit
from src.core.config import settings
from src.core.database import get_session
from src.main import app  # importing the app registers every table for create_all

# Tests keep their rate-limit counters in their own Redis database.
settings.redis_db = 1

# Tests run against a throwaway `<db>_test` database next to the dev one.
_app_url = settings.database_url
TEST_DB_NAME = f"{_app_url.database}_test"
TEST_DB_URL: URL = _app_url.set(database=TEST_DB_NAME)


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    """Run async tests on asyncio."""
    return "asyncio"


async def _admin(statement: str, database: str = "postgres") -> None:
    admin = create_async_engine(
        TEST_DB_URL.set(database=database), isolation_level="AUTOCOMMIT"
    )
    async with admin.connect() as conn:
        await conn.execute(text(statement))
    await admin.dispose()


@pytest.fixture(scope="session", autouse=True)
async def _empty_rate_limits(anyio_backend: str) -> None:
    """Start every test session with no rate-limit counters left over."""
    await rate_limit.limiter.storage.reset()


@pytest.fixture(scope="session")
async def db_engine(anyio_backend: str) -> AsyncGenerator[AsyncEngine, None]:
    """Create the test database and its tables once per test session."""
    await _admin(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}" WITH (FORCE)')
    await _admin(f'CREATE DATABASE "{TEST_DB_NAME}"')

    await _admin("CREATE EXTENSION IF NOT EXISTS timescaledb", TEST_DB_NAME)
    engine = create_async_engine(TEST_DB_URL)
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    # Hypertable and usage_hourly, as the migration creates them. Continuous
    # aggregates need a connection outside a transaction.
    for statement in TIMESCALE_SETUP:
        await _admin(statement, TEST_DB_NAME)

    yield engine

    await engine.dispose()
    await _admin(f'DROP DATABASE IF EXISTS "{TEST_DB_NAME}" WITH (FORCE)')


@pytest.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncGenerator[AsyncSession, None]:
    """Session inside a transaction that is rolled back after each test.

    Commits made by the code under test become SAVEPOINT releases, so nothing
    leaks between tests.
    """
    async with db_engine.connect() as conn:
        trans = await conn.begin()
        session = AsyncSession(
            bind=conn,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        )
        try:
            yield session
        finally:
            await session.close()
            await trans.rollback()


@pytest.fixture
async def client(db_session: AsyncSession) -> AsyncGenerator[AsyncClient, None]:
    """HTTP client for the app, with requests using the test session."""
    app.dependency_overrides[get_session] = lambda: db_session
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as ac:
        yield ac
    app.dependency_overrides.clear()


@pytest.fixture
def admin_headers() -> dict[str, str]:
    """Authorization header carrying the platform admin token."""
    return {"Authorization": f"Bearer {settings.admin_api_key.get_secret_value()}"}


async def make_tenant_headers(session: AsyncSession, name: str) -> dict[str, str]:
    """Create a tenant and return an Authorization header with its API key."""
    created = await create_tenant(session, name)
    return {"Authorization": f"Bearer {created.api_key.key}"}


@pytest.fixture
async def tenant_headers(db_session: AsyncSession) -> dict[str, str]:
    """Authorization header for a fresh tenant."""
    return await make_tenant_headers(db_session, "acme")
