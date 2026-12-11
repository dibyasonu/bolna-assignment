"""Per-tenant rate limits, shared by every API worker through Redis (`limits` library).

Use as a route dependency after the tenant is known, e.g.
`dependencies=[Depends(write_limit)]`; the tenant auth dependency stores
`request.state.tenant_id`. Over the limit: 429 with Retry-After.
"""

from collections.abc import Awaitable, Callable

from fastapi import HTTPException, Request, status
from limits import RateLimitItemPerSecond
from limits.aio.storage import RedisStorage
from limits.aio.strategies import FixedWindowRateLimiter

from src.core.config import settings

limiter = FixedWindowRateLimiter(RedisStorage(f"async+{settings.redis_url}"))


def _per_tenant(setting: str) -> Callable[[Request], Awaitable[None]]:
    """Dependency allowing `settings.<setting>` requests per second per tenant."""

    async def check(request: Request) -> None:
        rate = RateLimitItemPerSecond(getattr(settings, setting))
        if not await limiter.hit(rate, setting, str(request.state.tenant_id)):
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "Too many requests",
                headers={"Retry-After": "1"},
            )

    return check


read_limit = _per_tenant("rate_limit_reads_per_second")
write_limit = _per_tenant("rate_limit_writes_per_second")
