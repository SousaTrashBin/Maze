.PHONY: energy setup setup-runtime check lint typecheck unit integration e2e test workflows setup-tools

TEST_WORKERS ?= 1
TEST_TIMINGS_DIR ?= .cache/maze-tests

setup:
	uv sync --locked
	$(MAKE) setup-tools

setup-tools:
	uv run --locked --no-sync python -m scripts.setup_tools --download-cache "$${MAZE_DOWNLOAD_CACHE:-$${XDG_CACHE_HOME:-$$HOME/.cache}/maze-downloads}"

setup-runtime:
	uv sync --locked --no-dev
	uv run --locked --no-sync python -m scripts.setup_tools --profile runtime --download-cache "$${MAZE_DOWNLOAD_CACHE:-$${XDG_CACHE_HOME:-$$HOME/.cache}/maze-downloads}"

check: lint typecheck test energy workflows

lint:
	uv run --locked --no-sync ruff check .
	uv run --locked --no-sync ruff format --check .

typecheck:
	uv run --locked --no-sync mypy

unit:
	uv run --locked --no-sync python -m scripts.run_tests tests/unit --workers 1 --timings "$(TEST_TIMINGS_DIR)/unit.json"

integration:
	uv run --locked --no-sync python -m scripts.run_tests tests/integration --workers "$(TEST_WORKERS)" --timings "$(TEST_TIMINGS_DIR)/integration.json"

e2e:
	uv run --locked --no-sync python -m scripts.run_tests tests/e2e --workers "$(TEST_WORKERS)" --timings "$(TEST_TIMINGS_DIR)/e2e.json"

energy:
	uv run --locked --no-sync python -m unittest discover -s energy-test -p 'test_*.py'

test: unit integration e2e

workflows:
	@command -v actionlint >/dev/null || { echo 'Install actionlint first (macOS: brew install actionlint).'; exit 1; }
	actionlint
