from fastapi import Request
from fastapi.responses import JSONResponse
from loguru import logger


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Log the traceback once and return a generic 500 that leaks no internals."""
    logger.opt(exception=exc).error(
        "Unhandled exception on {} {} request_id={}",
        request.method,
        request.url.path,
        getattr(request.state, "request_id", "-"),
    )
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})
