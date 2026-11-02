SHELL := /usr/bin/env bash
VM ?=
S ?=
COMPOSE := bash compose.sh $(if $(VM),--vm $(VM))

.PHONY: up down logs ps metrics-up config build

up:
	$(COMPOSE) up -d --remove-orphans

down:
	AGRI_ALL_PROFILES=1 $(COMPOSE) down

logs:
	AGRI_ALL_PROFILES=1 $(COMPOSE) logs --tail=200 $(S)

ps:
	AGRI_ALL_PROFILES=1 $(COMPOSE) ps -a

metrics-up:
	AGRI_PROFILES=metrics $(COMPOSE) up -d --remove-orphans

config:
	AGRI_ALL_PROFILES=1 $(COMPOSE) config --quiet

build:
	AGRI_ALL_PROFILES=1 $(COMPOSE) build
