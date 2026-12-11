from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from src.core.config import settings

engine = create_async_engine(
    settings.database_url,
    echo=settings.sql_echo,
    pool_pre_ping=True,
    connect_args={
        "server_settings": {"statement_timeout": str(settings.statement_timeout_ms)}
    },
)
SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """Request-scoped session that commits at the boundary.

    Commits after the handler returns; if the handler raises, the commit is
    skipped and leaving the ``async with`` rolls the transaction back.
    """
    async with SessionLocal() as session:
        yield session
        await session.commit()


DbSessionDep = Annotated[AsyncSession, Depends(get_session)]
