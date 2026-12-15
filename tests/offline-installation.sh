#!/usr/bin/env bash
# Проверяет только старт диагностики из локальных образов (принцип VII).
set -euo pipefail
cd "$(dirname "$0")/.."
export POSTGRES_PASSWORD="$(openssl rand -hex 32)"
project="docsys-offline-$(openssl rand -hex 6)"
export DOCSYS_PORT=0
: "${DOCSYS_TEST_IMAGE:?Set DOCSYS_TEST_IMAGE to a locally built Docsys image}"

compose() {
  docker compose -p "$project" -f compose.yaml -f - "$@" <<'YAML'
services:
  app:
    image: ${DOCSYS_TEST_IMAGE}
  db:
    volumes:
      - type: tmpfs
        target: /var/lib/postgresql/data
networks:
  default:
    internal: true
YAML
}

trap 'compose down' EXIT
compose up --no-build --pull never --wait --wait-timeout 90
test "$(docker network inspect "${project}_default" --format '{{.Internal}}')" = true
compose exec -T app python -c '
import json
from urllib.request import urlopen

with urlopen("http://127.0.0.1:8000/api/health", timeout=5) as response:
    state = json.load(response)
    if not (state["postgres"] and state["git"] and state["code"] == "installation.ready"):
        raise SystemExit("Dependencies unavailable")
with urlopen("http://127.0.0.1:8000/", timeout=5) as response:
    if b"Docsys" not in response.read():
        raise SystemExit("Missing frontend")
print("Offline: API, PostgreSQL, Git CLI, HTML OK")
'
