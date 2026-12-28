.PHONY: install up up-mock down test lint typecheck check demo clean

install:
	python3 -m pip install -e ".[dev,mavlink]"

up:
	docker compose up --build

up-mock:
	docker compose -f docker-compose.mock.yml up --build

down:
	docker compose down -v
	docker compose -f docker-compose.mock.yml down -v

run-local:
	UAV_ADAPTER=mock uvicorn uav_c2.core.app:app --reload --host 0.0.0.0 --port 8000

test:
	pytest -v --cov=uav_c2 --cov-report=term-missing

lint:
	ruff check src tests scripts

typecheck:
	mypy src

check: lint typecheck test

demo:
	python3 scripts/run_demo_scenario.py --base-url http://localhost:8000

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache htmlcov .coverage data/
