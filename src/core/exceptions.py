from fastapi import Request
from fastapi.responses import JSONResponse
from loguru import logger
from sqlalchemy.exc import DBAPIError


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Log the traceback once and return a generic 500 that leaks no internals."""
    logger.opt(exception=exc).error(
        "Unhandled exception on {} {} request_id={}",
        request.method,
        request.url.path,
        getattr(request.state, "request_id", "-"),
    )
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


# Postgres's error code for a statement cancelled by statement_timeout.
_QUERY_CANCELED = "57014"


async def database_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """A query stopped by statement_timeout is a 503; anything else is a 500."""
    if isinstance(exc, DBAPIError) and getattr(exc.orig, "sqlstate", None) == (
        _QUERY_CANCELED
    ):
        return JSONResponse(
            status_code=503,
            content={"detail": "Query took too long; narrow the request"},
        )
    return await unhandled_exception_handler(request, exc)
