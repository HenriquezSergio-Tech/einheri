#!/usr/bin/env bash
set -euo pipefail

export UV_CACHE_DIR="${UV_CACHE_DIR:-/tmp/einheri-uv-cache}"

uv sync --extra dev
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
uv run python -m compileall -q src
git diff --check

# The WebUI ships in the wheel and sdist, so a release build needs Node (webui/.nvmrc).
if ! command -v npm >/dev/null 2>&1; then
  echo "release-check: npm not found; install Node $(cat webui/.nvmrc) LTS to build the WebUI" >&2
  exit 1
fi
npm --prefix webui ci --ignore-scripts
npm --prefix webui run typecheck
npm --prefix webui run lint
npm --prefix webui test
npm --prefix webui run build

dirty_args=()
if ! git diff --quiet || ! git diff --cached --quiet; then
  dirty_args=(--dirty)
fi
rm -rf dist
uv build
uv run python scripts/verify-dist.py dist
uv run python -m einheri.release --dist dist --commit "$(git rev-parse HEAD)" "${dirty_args[@]}"
