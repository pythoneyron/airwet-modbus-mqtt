COMPOSE := docker compose
TEST := $(COMPOSE) run --rm --build test

.PHONY: help build up demo subscribe down logs ps test lint format format-check typecheck coverage check

help:
	@printf '%s\n' \
		'make help         Show available commands' \
		'make build        Build application and test images' \
		'make up           Build and start services (set APP_MODE)' \
		'make demo         Build and start app in demo mode and Mosquitto' \
		'make subscribe    Subscribe to zone MQTT topics' \
		'make down         Stop and remove services' \
		'make logs         Show service logs' \
		'make ps           Show service status' \
		'make test         Run pytest' \
		'make lint         Run Ruff lint checks' \
		'make format       Format source files on the host' \
		'make format-check Check formatting' \
		'make typecheck    Run mypy' \
		'make coverage     Run pytest with coverage' \
		'make check        Run lint, format check, typecheck and tests'

build:
	$(COMPOSE) --profile test build app test

up:
	$(COMPOSE) up -d --build --wait

demo:
	APP_MODE=demo $(COMPOSE) up -d --build --wait app mosquitto

subscribe:
	$(COMPOSE) exec mosquitto mosquitto_sub -t 'airwet/zones/+' -q 1 -v

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs

ps:
	$(COMPOSE) ps --all

test:
	$(TEST) python -m pytest

lint:
	$(TEST) ruff check .

format:
	$(COMPOSE) run --rm --build --user "$$(id -u):$$(id -g)" \
		--volume "$(CURDIR)/src:/app/src" \
		--volume "$(CURDIR)/tests:/app/tests" \
		test ruff format --no-cache .

format-check:
	$(TEST) ruff format --check .

typecheck:
	$(TEST) mypy

coverage:
	$(TEST) python -m pytest --cov=airwet

check:
	$(TEST) sh -ec '\
		printf "\n=== Ruff lint ===\n"; \
		ruff check .; \
		printf "\n=== Ruff format check ===\n"; \
		ruff format --check .; \
		printf "\n=== mypy ===\n"; \
		mypy; \
		printf "\n=== pytest ===\n"; \
		python -m pytest'
