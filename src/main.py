from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi_pagination import add_pagination
from loguru import logger
from sqlalchemy import literal
from sqlalchemy.exc import DBAPIError
from sqlmodel import select

from src.apps.tenants.router import router as tenants_router
from src.apps.usage.router import router as usage_router
from src.core.config import settings
from src.core.database import DbSessionDep, engine
from src.core.exceptions import database_error_handler, unhandled_exception_handler
from src.core.logging import configure_logging
from src.core.middleware import request_logging_middleware

configure_logging(settings.log_level, settings.app_env)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    """Startup / shutdown hooks for the application."""
    logger.info("Starting {} env={}", settings.app_name, settings.app_env)
    yield
    await engine.dispose()
    logger.info("Shutdown complete for {} (engine disposed)", settings.app_name)


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
app.middleware("http")(request_logging_middleware)
app.add_exception_handler(Exception, unhandled_exception_handler)
app.add_exception_handler(DBAPIError, database_error_handler)
app.include_router(usage_router, prefix="/v1")
app.include_router(tenants_router, prefix="/v1/admin")
add_pagination(app)
# A small dashboard over this API: open /ui and paste a tenant API key.
app.mount("/ui", StaticFiles(directory="src/static", html=True), name="ui")


@app.get("/healthcheck", tags=["health"])
async def healthcheck(session: DbSessionDep) -> dict[str, str]:
    """Return ok when the API is up and can reach Postgres."""
    await session.exec(select(literal(1)))
    return {"status": "ok"}
