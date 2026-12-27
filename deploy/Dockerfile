FROM python:3.14-slim-bookworm@sha256:b295aff0442bf828c71e01c8e6f4eab2076635fd84acc31099132efda6baffb7 AS server
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir uv==0.10.1
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-cache
COPY src/ /app/src/
RUN install -d -m 0700 -o 10001 -g 10001 /var/lib/docsys/git
ENV PYTHONDONTWRITEBYTECODE=1
USER 10001:10001

FROM server AS migrator
COPY alembic.ini ./
ENV PYTHONPATH=/app/src
CMD ["/app/.venv/bin/alembic", "upgrade", "head"]

FROM server AS bootstrap
ENV PYTHONPATH=/app/src
CMD ["/app/.venv/bin/python", "-m", "docsys.storage.bootstrap"]

FROM node:24-bookworm-slim@sha256:115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8 AS web
WORKDIR /frontend
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM server
COPY --from=web /frontend/dist/ /app/frontend/dist/
CMD ["/app/.venv/bin/uvicorn", "docsys.api.main:app", "--app-dir", "src", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
