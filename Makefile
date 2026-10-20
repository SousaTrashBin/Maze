.PHONY: setup setup-runtime check lint typecheck unit integration e2e test workflows setup-tools

setup:
	uv sync --locked
	$(MAKE) setup-tools

setup-tools:
	uv run --locked --no-sync python -m scripts.setup_tools

setup-runtime:
	uv sync --locked --no-dev
	uv run --locked --no-sync python -m scripts.setup_tools --profile runtime

check: lint typecheck test workflows

lint:
	uv run --locked --no-sync ruff check .
	uv run --locked --no-sync ruff format --check .

typecheck:
	uv run --locked --no-sync mypy

unit:
	uv run --locked --no-sync python -m unittest discover -s tests/unit -t . -v

integration:
	uv run --locked --no-sync python -m unittest discover -s tests/integration -t . -v

e2e:
	uv run --locked --no-sync python -m unittest discover -s tests/e2e -t . -v

test: unit integration e2e

workflows:
	@command -v actionlint >/dev/null || { echo 'Install actionlint first (macOS: brew install actionlint).'; exit 1; }
	actionlint
