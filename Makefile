.PHONY: css test lint format migrate run up down

css:  ## Build static/css/app.css with Tailwind standalone CLI
	./scripts/tailwind.sh

test:
	pytest --cov

lint:
	ruff check . && ruff format --check .

format:
	ruff check --fix . && ruff format .

migrate:
	python manage.py migrate

run:
	python manage.py runserver

up:
	docker compose up --build

down:
	docker compose down
