.PHONY: help install test backend-test frontend-build bench loadtest up down logs clean seed

help:
	@echo "make install       - install backend + frontend dependencies"
	@echo "make test          - run backend unit/API tests"
	@echo "make backend-test  - run backend tests only"
	@echo "make bench         - run backend performance benchmarks"
	@echo "make loadtest      - run HTTP load test against localhost:8000"
	@echo "make frontend-build- build the Next.js production bundle"
	@echo "make seed          - regenerate the synthetic sample history snapshot"
	@echo "make up            - start the full Docker Compose stack"
	@echo "make down          - stop the stack"
	@echo "make logs          - follow backend + frontend logs"

install:
	python3 -m pip install -r backend/requirements.txt
	cd frontend && npm ci

test: backend-test

backend-test:
	cd backend && PYTHONPATH=. python -m pytest -q

bench:
	cd backend && PYTHONPATH=. python scripts/run_benchmarks.py --iterations 3

loadtest:
	cd backend && PYTHONPATH=. python scripts/load_test.py --base-url http://localhost:8000 --concurrency 8 --requests 80

frontend-build:
	cd frontend && npm run build

seed:
	cd backend && python scripts/seed_sample_history.py

up:
	docker compose up --build -d

down:
	docker compose down

logs:
	docker compose logs -f

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf frontend/.next frontend/node_modules