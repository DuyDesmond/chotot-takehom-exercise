.PHONY: run test

PORT ?= 8080
TEST_PROJECT ?= listing-moderation-test

ifeq ($(OS),Windows_NT)
## run: start PostgreSQL and the moderation service in the foreground on $(PORT).
run:
	@cmd /C "set PORT=$(PORT) && docker compose up --build --abort-on-container-exit --remove-orphans & docker compose down --remove-orphans"

## test: run unit and PostgreSQL integration tests in isolated containers and clean up.
test:
	@cmd /V:ON /C "docker compose -p $(TEST_PROJECT) -f compose.test.yaml up --build --abort-on-container-exit --exit-code-from test & set STATUS=!ERRORLEVEL! & docker compose -p $(TEST_PROJECT) -f compose.test.yaml down -v --remove-orphans & exit /B !STATUS!"
else
SHELL := /bin/sh

## run: start PostgreSQL and the moderation service in the foreground on $(PORT).
run:
	@trap 'docker compose down --remove-orphans' INT TERM EXIT; \
	PORT=$(PORT) docker compose up --build --abort-on-container-exit --remove-orphans

## test: run unit and PostgreSQL integration tests in isolated containers and clean up.
test:
	@set +e; \
	docker compose -p $(TEST_PROJECT) -f compose.test.yaml up --build --abort-on-container-exit --exit-code-from test; \
	STATUS=$$?; \
	docker compose -p $(TEST_PROJECT) -f compose.test.yaml down -v --remove-orphans; \
	exit $$STATUS
endif
