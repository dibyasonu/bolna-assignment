# Usage Events Service

Backend that records usage events for a multi-tenant SaaS and lets each tenant query its own usage. Python, FastAPI, PostgreSQL.

## Run locally

Needs Docker (Compose v2), plus [uv](https://docs.astral.sh/uv/) for linting and type checks.

```bash
make up
```

Starts Postgres, applies migrations, then serves the API on http://localhost:8000. API docs at http://localhost:8000/docs.

Settings are read from environment variables (`POSTGRES_*`, `APP_ENV`, `LOG_LEVEL`, ...). `.env.example` is the committed template. On first run, `make up` copies it to `.env` (gitignored) with a random `POSTGRES_PASSWORD`; edit `.env` to override anything.

## Common commands

```bash
make help       # list all targets
make test       # pytest against a throwaway Postgres database, inside compose
make lint       # ruff, ty, hygiene hooks
make revision m="add events table"   # autogenerate a migration
make seed       # WIPE data, load 100 tenants + 50M events (about 6 min)
make loadtest   # live Locust UI on http://localhost:8089; host=<url> to target prod
make loadtest time=2m   # headless run with a summary table (used for the log below)
```

## Layout

```
src/
  core/        config, database (engine + session dependency), logging
  apps/        one package per feature: models, schemas, router, service
  main.py      FastAPI app, lifespan, router wiring
alembic/       migrations
scripts/       seed.py (bulk data), loadtest/locustfile.py (Locust)
tests/
```
