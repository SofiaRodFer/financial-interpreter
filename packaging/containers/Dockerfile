# syntax=docker/dockerfile:1
FROM node:24-bookworm-slim AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
COPY src/financial_interpreter/static/theme.css /build/src/financial_interpreter/static/theme.css
RUN npm test && npm run build

FROM python:3.12-slim-bookworm AS builder
WORKDIR /build
COPY pyproject.toml README.md ./
COPY src/ src/
COPY --from=frontend /build/src/financial_interpreter/static/documents/ src/financial_interpreter/static/documents/
RUN python -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir '.[postgres,oci]'

FROM caddy:2.11.7-alpine@sha256:d8542f48d34a9cf4e4c11a478865229840e87e4c96ea3f439101f31a5d35f75f AS edge-test

FROM builder AS test
COPY --from=edge-test /usr/bin/caddy /usr/local/bin/caddy
RUN apt-get update && apt-get install -y --no-install-recommends git openssl curl && rm -rf /var/lib/apt/lists/*
RUN /opt/venv/bin/pip install --no-cache-dir '.[dev]'
COPY tests/ tests/
COPY scripts/check.py scripts/check_supabase.py scripts/secrets.py scripts/
COPY packaging/containers/ packaging/containers/
COPY packaging/oci/ packaging/oci/
RUN CADDY_BINARY=/usr/local/bin/caddy /opt/venv/bin/python scripts/check.py

FROM python:3.12-slim-bookworm AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates tesseract-ocr tesseract-ocr-por poppler-utils \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 app && useradd --uid 10001 --gid app --no-create-home app
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1 \
    APP_RUNTIME_MODE=hosted HOME=/tmp
LABEL org.opencontainers.image.source="https://github.com/SofiaRodFer/financial-interpreter"
WORKDIR /app
USER 10001:10001
ENTRYPOINT ["python", "-m", "financial_interpreter.entrypoints.hosted"]
CMD ["api"]
