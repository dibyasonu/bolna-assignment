.DEFAULT_GOAL := help
.PHONY: help install up down logs lint fmt test migrate revision seed db-snapshot db-restore loadtest capacity perf-report

help: ## Show available commands
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

install: ## Install deps and git hooks
	uv sync
	uv run pre-commit install

# Created once from the template, with random secrets. Never committed.
.env:
	sed -e "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$$(openssl rand -hex 16)/" \
	    -e "s/^ADMIN_API_KEY=.*/ADMIN_API_KEY=$$(openssl rand -hex 32)/" \
	    -e "s/^REDIS_PASSWORD=.*/REDIS_PASSWORD=$$(openssl rand -hex 16)/" \
	    .env.example > .env
	@echo "Created .env with a random POSTGRES_PASSWORD, ADMIN_API_KEY and REDIS_PASSWORD"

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

# The whole Postgres volume as one file, so a 50M seed is restored in a minute
# instead of re-generated. The db is stopped first so the copy is consistent.
SNAPSHOT := .seed/db-tsdb.tar.zst
# Each seed issues new API keys; the snapshot keeps the ones matching its data.
SNAPSHOT_KEYS := .seed/db-tsdb.keys.csv
DB_VOLUME := usage_events-tsdb-data
VOLUME_TAR = docker run --rm -v $(DB_VOLUME):/data -v "$$(pwd)/.seed":/backup postgres:18.3-trixie

db-snapshot: ## Save the database volume to .seed/db-tsdb.tar.zst (e.g. right after make seed)
	docker compose stop db
	$(VOLUME_TAR) sh -c 'tar -C /data -cf - . | zstd -T0 -3 -f -o /backup/db-tsdb.tar.zst && chown $(shell id -u):$(shell id -g) /backup/db-tsdb.tar.zst'
	cp .seed/tenant_keys.csv $(SNAPSHOT_KEYS)
	docker compose start db

db-restore: ## Replace the database volume with .seed/db-tsdb.tar.zst
	test -f $(SNAPSHOT) && test -f $(SNAPSHOT_KEYS)
	docker compose stop db
	$(VOLUME_TAR) sh -c 'find /data -mindepth 1 -delete && zstd -dc /backup/db-tsdb.tar.zst | tar -C /data -xf -'
	cp $(SNAPSHOT_KEYS) .seed/tenant_keys.csv
	docker compose start db

# Load test knobs: make loadtest host=https://... users=100 profile=read-heavy
# profile=normal: mixed traffic, 1 writer per 3 dashboard readers (default).
# profile=read-heavy: readers all hit the biggest tenant with 90-day aggregations.
# profile=write-heavy: writers only, to find the ingest ceiling (events/s).
host ?= http://localhost:8000
users ?= 50
profile ?= normal
PROFILE_normal := Writer Reader
PROFILE_read-heavy := Writer HeavyReader
PROFILE_write-heavy := Writer
PROFILE_stress := Writer Reader HeavyReader
LOCUST = uv run locust --host $(host) $(PROFILE_$(profile))
RESULTS := scripts/loadtest/results

api-loadtest: .env ## Restart the API as load tests expect: 4 workers, rate limits too high to hit
	API_WORKERS=4 RATE_LIMIT_READS_PER_SECOND=1000000 RATE_LIMIT_WRITES_PER_SECOND=1000000 \
	    docker compose up -d --force-recreate api

# Every run serves the live UI on http://localhost:8089. Timed and capacity runs
# start by themselves (--autostart) and quit 60 s after finishing.
loadtest: ## Live UI on http://localhost:8089 against $(host); time=2m starts it and stops after 2m
	mkdir -p $(RESULTS)
	$(LOCUST) -f scripts/loadtest/locustfile.py \
	  --users $(users) --spawn-rate 10 \
	  $(if $(time),--autostart --autoquit 60 --run-time $(time)) \
	  --csv $(RESULTS)/run --html $(RESULTS)/report.html

# run=N also saves the result as docs/perf/run<N>-<profile>.csv and redraws the report.
capacity: ## Step load with live UI on :8089 until a target is missed: make capacity profile=read-heavy run=3
	mkdir -p $(RESULTS)
	$(LOCUST) -f scripts/loadtest/locustfile.py,scripts/loadtest/capacity.py \
	  --autostart --autoquit 60 --processes 4 --html $(RESULTS)/capacity-$(profile).html
	mv $(RESULTS)/capacity.csv $(RESULTS)/capacity-$(profile).csv
	column -s, -t $(RESULTS)/capacity-$(profile).csv
	$(if $(run),cp $(RESULTS)/capacity-$(profile).csv docs/perf/run$(run)-$(profile).csv && $(MAKE) perf-report)

# Writers 2 : everyday readers 2 : heavy readers 1, so reads and writes both push hard.
STRESS_USERS := '[{"user_class_name":"Writer","weight":2},{"user_class_name":"Reader","weight":2},{"user_class_name":"HeavyReader","weight":1}]'
PSQL = docker compose exec -T db sh -c 'psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB" -P pager=off -c "$$0"'

stress: ## All traffic at once, adding users until throughput stops growing; run `make api-loadtest` first
	mkdir -p $(RESULTS)
	@# Query timings need pg_stat_statements (enabled with TimescaleDB); skip if absent.
	-$(PSQL) "SELECT pg_stat_statements_reset()" >/dev/null
	$(LOCUST) Writer Reader HeavyReader -f scripts/loadtest/locustfile.py,scripts/loadtest/stress.py \
	  --config-users $(STRESS_USERS) \
	  --autostart --autoquit 60 --processes 4 --html $(RESULTS)/stress.html
	-$(PSQL) "SELECT calls, round(total_exec_time) AS total_ms, round(mean_exec_time::numeric, 1) AS mean_ms, left(regexp_replace(query, '\s+', ' ', 'g'), 140) AS query FROM pg_stat_statements ORDER BY total_exec_time DESC LIMIT 12" > $(RESULTS)/stress-queries.txt
	column -s, -t $(RESULTS)/stress.csv

perf-report: ## Redraw docs/perf charts and the tables in docs/performance.md
	uv run python -m scripts.loadtest.report
