from sqlalchemy.exc import DBAPIError
from starlette.requests import Request

from src.core.exceptions import database_error_handler


async def test_query_stopped_by_statement_timeout_is_503() -> None:
    """Postgres cancelling a slow query (57014) becomes a 503, not a 500."""
    canceled = type("QueryCanceled", (Exception,), {"sqlstate": "57014"})()
    request = Request({"type": "http", "method": "GET", "path": "/v1/usage"})

    response = await database_error_handler(
        request, DBAPIError("SELECT ...", None, canceled)
    )

    assert response.status_code == 503
