#!/usr/bin/env bash
# Stage the docker build context and build the gaia-gateway image.
#
# GAIA runs on the Tau fork (a Python project), so the image needs both trees.
# This script:
#   1. clones/updates the Tau checkout if missing (TAU_SRC, default ../tau)
#   2. copies GAIA + Tau into docker/context/{gaia,tau}
#   3. runs docker build  (skipped with STAGE_ONLY=1 — CI does its own buildx)
#
# Usage: ./docker/build.sh [image-tag]              (default: gaia:local)
#        STAGE_ONLY=1 ./docker/build.sh             (context only, no build)
set -euo pipefail

cd "$(dirname "$0")/.."
GAIA_DIR="$PWD"
TAG="${1:-gaia:local}"
TAU_SRC="${TAU_SRC:-$GAIA_DIR/../tau}"
TAU_REPO="${TAU_REPO:-https://github.com/colbymbrown/tau}"

# uv.lock resolves tau-ai from the sibling "../tau" path; the context mirrors that
# layout (context/gaia and context/tau), so no lock rewrite is needed.
if [ ! -d "$TAU_SRC" ]; then
	echo "Tau checkout not found at $TAU_SRC; cloning $TAU_REPO"
	git clone --depth 1 "$TAU_REPO" "$TAU_SRC"
fi

CTX=docker/context
rm -rf "$CTX"
mkdir -p "$CTX/gaia"
cp -r gaia pyproject.toml uv.lock README.md "$CTX/gaia/" 2>/dev/null || cp -r gaia pyproject.toml README.md "$CTX/gaia/"
# The lock lives one level up from the source tree, so the staged layout still
# puts tau beside gaia (context/tau from context/gaia/../tau).
cp -r "$TAU_SRC" "$CTX/tau"
rm -rf "$CTX/tau/.git" "$CTX/tau/.venv" "$CTX/tau/.mypy_cache" "$CTX/tau/.pytest_cache" "$CTX/tau/.ruff_cache"
find "$CTX/tau" -name '__pycache__' -type d -prune -exec rm -rf {} +
cp docker/Dockerfile "$CTX/Dockerfile"

if [ "${STAGE_ONLY:-0}" = "1" ]; then
	echo "Staged $CTX (STAGE_ONLY — skipping docker build)"
	exit 0
fi

docker build -t "$TAG" "$CTX"
echo "Built $TAG — start it with: docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d"
