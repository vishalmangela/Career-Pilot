# CareerPilot AI - convenience wrapper around scripts/*.sh (Linux, macOS, WSL).
#
# Every target calls the same script or command the documentation describes, so nothing here is the only way
# to do something. On Windows use the PowerShell scripts (scripts\*.ps1) directly; they do the same work.
#
# NOT EXECUTED where it was written: `make` is not installed on the development machine. The CI job
# "packaging" runs `make --dry-run help` to keep the file parseable.

SHELL := /usr/bin/env bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help

PROJECT ?= careerpilot
ENV_FILE ?= .env
COMPOSE_DIR := infrastructure/docker
COMPOSE := docker compose -p $(PROJECT) --env-file $(ENV_FILE) -f $(COMPOSE_DIR)/compose.prod.yml
DEV_COMPOSE := docker compose -p careerpilot-dev -f $(COMPOSE_DIR)/compose.dev.yml
PYTHON ?= uv run python

export CP_COMPOSE_PROJECT := $(PROJECT)
export CP_ENV_FILE := $(abspath $(ENV_FILE))

.PHONY: help install start stop down status logs config owner backup backup-encrypted verify-backup restore \
        upgrade rollback dev-up dev-down dev-temporal lint test test-operations images

help: ## Show this list
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z_-]+:.*## / {printf "  %-18s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# ---------------------------------------------------------------- production stack

install: ## First installation: create .env with generated secrets, build, start, wait for ready
	scripts/install.sh

start: ## Start (or re-create after a configuration change) the stack; migrations run first
	scripts/start.sh

stop: ## Stop the containers; data and containers are kept
	scripts/stop.sh

down: ## Stop and remove containers and networks; named volumes (all data) are kept
	scripts/stop.sh --down

status: ## Container state and health
	$(COMPOSE) ps

logs: ## Follow logs (SERVICE=api to narrow)
	$(COMPOSE) logs --tail 200 -f $(SERVICE)

config: ## Check that the Compose configuration resolves with the current env file
	$(COMPOSE) config --quiet && echo "configuration ok"

owner: ## Create the first owner account (asks for e-mail, name and password)
	scripts/bootstrap-owner.sh

# ---------------------------------------------------------------- backup, restore, upgrade

backup: ## Back up database + documents into ./backups (encrypted when CP_BACKUP_PASSPHRASE is set)
	scripts/backup.sh

backup-encrypted: ## Back up and encrypt; asks for the passphrase when CP_BACKUP_PASSPHRASE is not set
	scripts/backup.sh --encrypt

verify-backup: ## Check an archive against its manifest: make verify-backup ARCHIVE=backups/<file>
	@test -n "$(ARCHIVE)" || { echo "usage: make verify-backup ARCHIVE=backups/<file>"; exit 2; }
	scripts/backup.sh --verify "$(ARCHIVE)"

restore: ## Restore into a clean installation: make restore ARCHIVE=backups/<file> [REPLACE=1]
	@test -n "$(ARCHIVE)" || { echo "usage: make restore ARCHIVE=backups/<file> [REPLACE=1]"; exit 2; }
	scripts/restore.sh "$(ARCHIVE)" $(if $(REPLACE),--replace,)

upgrade: ## Backup, keep the running images as :rollback, build or pull, migrate, restart, wait for ready
	scripts/upgrade.sh

rollback: ## Put the previous images back (migrations are not reversed - see DEPLOYMENT.md)
	scripts/upgrade.sh --rollback

images: ## Build the production images without starting anything
	$(COMPOSE) build
	$(COMPOSE) build ops

# ---------------------------------------------------------------- development

dev-up: ## Development database and cache only (project careerpilot-dev, ports 4132 and 4179)
	$(DEV_COMPOSE) up -d postgres redis

dev-temporal: ## Development Temporal server (ports 4133 and 4134)
	$(DEV_COMPOSE) --profile temporal up -d temporal

dev-down: ## Stop the development containers; their volumes are kept
	$(DEV_COMPOSE) stop

lint: ## Static checks
	uv run ruff check .

test: ## Regression suite (needs dev-up). External actions are forced to the sandbox by the test harness
	PYTHONUTF8=1 uv run pytest -q

test-operations: ## Acceptance tests 23, 24 and 28: builds and starts a throw-away stack named careerpilot-optest
	CP_RUN_DOCKER_TESTS=1 PYTHONUTF8=1 uv run pytest tests/acceptance/test_operations.py -q -p no:cacheprovider
