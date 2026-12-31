.PHONY: install certs up down up-edge down-edge netem-blackout run-local test lint typecheck cpp-test bench check demo clean

install:
	python3 -m pip install -e ".[dev,mavlink,edge]"

certs:
	bash scripts/gen_dev_certs.sh certs

up:
	docker compose up --build -d

down:
	docker compose down -v

up-edge: certs
	docker compose -f docker-compose.yml -f docker-compose.edge.yml up --build -d

down-edge:
	docker compose -f docker-compose.yml -f docker-compose.edge.yml down -v

netem-blackout:
	bash scripts/netem_ew.sh blackout 15

run-local:
	UAV_ADAPTER=mock uvicorn uav_c2.core.app:app --reload --host 0.0.0.0 --port 8000

test:
	pytest -v --cov=uav_c2 --cov-report=term-missing

lint:
	ruff check src tests scripts

typecheck:
	mypy src

cpp-test:
	cd edge-agent && cmake --preset sanitizers && cmake --build --preset sanitizers -j && ctest --preset sanitizers --output-on-failure

bench:
	cd edge-agent && cmake --preset release && cmake --build --preset release --target edge_bench -j
	python3 scripts/bench_edge_vs_python.py --frames 500

check: lint typecheck test

demo:
	python3 scripts/run_demo_scenario.py --base-url http://localhost:8000

clean:
	rm -rf .pytest_cache .mypy_cache .ruff_cache htmlcov .coverage data/ certs/ edge-agent/build/
