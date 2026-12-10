import time
from collections.abc import Awaitable, Callable
from uuid import uuid4

from fastapi import Request, Response
from loguru import logger


async def request_logging_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Log one line per request with status and latency, tagged with a request id.

    Reuses an incoming ``x-request-id`` header if present and echoes it back.
    """
    request_id = request.headers.get("x-request-id") or str(uuid4())
    request.state.request_id = request_id
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        # Traceback is logged once, by the unhandled-exception handler.
        logger.error(
            "{} {} failed after {:.2f}ms request_id={}",
            request.method,
            request.url.path,
            (time.perf_counter() - start) * 1000,
            request_id,
        )
        raise
    logger.info(
        "{} {} -> {} in {:.2f}ms request_id={}",
        request.method,
        request.url.path,
        response.status_code,
        (time.perf_counter() - start) * 1000,
        request_id,
    )
    response.headers["x-request-id"] = request_id
    return response
