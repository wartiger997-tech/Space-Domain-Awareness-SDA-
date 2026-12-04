.PHONY: help install test backend-test frontend-build bench bench-cold loadtest soak sbom up down logs clean seed

help:
	@echo "make install       - install backend + frontend dependencies"
	@echo "make test          - run backend unit/API tests"
	@echo "make backend-test  - run backend tests only"
	@echo "make bench         - run backend performance benchmarks"
	@echo "make bench-cold    - run benchmarks with a cold screening cache"
	@echo "make loadtest      - run HTTP load test against localhost:8000"
	@echo "make soak          - run a 5-minute soak test with SLO checks"
	@echo "make sbom          - generate a CycloneDX SBOM"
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

bench-cold:
	cd backend && PYTHONPATH=. python scripts/run_benchmarks.py --iterations 3 --no-cache

loadtest:
	cd backend && PYTHONPATH=. python scripts/load_test.py --base-url http://localhost:8000 --concurrency 8 --requests 80

soak:
	cd backend && PYTHONPATH=. python scripts/soak_test.py --base-url http://localhost:8000 --duration 300

sbom:
	cd backend && python scripts/generate_sbom.py --output sbom.json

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