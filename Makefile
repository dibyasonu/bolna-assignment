.DEFAULT_GOAL := help
.PHONY: help install up down logs lint fmt test migrate revision seed loadtest

help: ## Show available commands
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

install: ## Install deps and git hooks
	uv sync
	uv run pre-commit install

# Created once from the template, with random secrets. Never committed.
.env:
	sed -e "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$$(openssl rand -hex 16)/" \
	    -e "s/^ADMIN_API_KEY=.*/ADMIN_API_KEY=$$(openssl rand -hex 32)/" \
	    .env.example > .env
	@echo "Created .env with a random POSTGRES_PASSWORD and ADMIN_API_KEY"

up: .env ## Start Postgres, run migrations, start the API (http://localhost:8000/docs)
	docker compose up --build

down: ## Stop containers (keeps the DB volume)
	docker compose down

logs: ## Follow API logs
	docker compose logs -f api

lint: ## Run all pre-commit hooks (ruff, ty, hygiene)
	uv run pre-commit run -a

fmt: ## Format and autofix
	uv run ruff format src tests alembic scripts
	uv run ruff check --fix src tests alembic scripts

test: .env ## Run tests against Postgres in Docker
	docker compose run --rm api pytest -vv

migrate: .env ## Apply migrations
	docker compose run --rm migrator

revision: .env ## Autogenerate a migration: make revision m="add events"
	docker compose run --rm --user "$$(id -u):$$(id -g)" api alembic revision --autogenerate -m "$(m)"

seed: .env ## WIPE data, load 100 tenants + 50M events. Smaller: make seed args="--events 1000000"
	docker compose run --rm --user "$$(id -u):$$(id -g)" api python -m scripts.seed $(args)

# Load test knobs: make loadtest host=https://... users=100
# Add time=2m for a headless run that prints a summary (used for the README log).
host ?= http://localhost:8000
users ?= 50
loadtest: ## Live UI at http://localhost:8089 against $(host); time=2m runs headless
	mkdir -p scripts/loadtest/results
	uv run locust -f scripts/loadtest/locustfile.py --host $(host) \
	  --users $(users) --spawn-rate 10 \
	  $(if $(time),--headless --run-time $(time) --only-summary) \
	  --csv scripts/loadtest/results/run --html scripts/loadtest/results/report.html
