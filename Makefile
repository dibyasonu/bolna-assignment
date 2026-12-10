.DEFAULT_GOAL := help
.PHONY: help install up down logs lint fmt test migrate revision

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
	uv run ruff format src tests alembic
	uv run ruff check --fix src tests alembic

test: .env ## Run tests against Postgres in Docker
	docker compose run --rm api pytest -vv

migrate: .env ## Apply migrations
	docker compose run --rm migrator

revision: .env ## Autogenerate a migration: make revision m="add events"
	docker compose run --rm --user "$$(id -u):$$(id -g)" api alembic revision --autogenerate -m "$(m)"
