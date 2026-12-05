# syntax=docker/dockerfile:1.7
FROM python:3.14-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY README.md alembic.ini ./
COPY src ./src
COPY migrations ./migrations
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev

FROM python:3.14-slim
# Links the GHCR package to the repo; the deploy also prunes old images by this label.
LABEL org.opencontainers.image.source=https://github.com/Bhaveshupadhyay/free-pooja-backend
RUN useradd --create-home --uid 10001 app
WORKDIR /app
COPY --from=builder --chown=app:app /app /app
# LOCAL_STORAGE_DIR (dev/staging only) must be writable by the app user. Mount a volume
# here to keep clips across container replacements; production uses R2 (or Supabase Storage).
RUN mkdir -p /app/.data/storage && chown -R app:app /app/.data
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1 LOG_JSON=true
USER app
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz').status==200 else 1)"
# Uvicorn must not rewrite the client address from forwarded headers: the app decides
# which header to believe, and only from TRUSTED_PROXIES (see api/deps.get_client_ip).
CMD ["uvicorn", "--factory", "free_pooja.main:create_app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
