# syntax=docker/dockerfile:1.7

# ---- build stage: resolve the locked dependencies into a virtualenv -----------------
FROM python:3.13-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.32 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# Dependencies first, so source edits do not invalidate this layer.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --all-extras --no-install-project

COPY src ./src
RUN uv sync --locked --no-dev --all-extras --no-editable

# ---- runtime stage: Chromium and its libraries, non-root user ----------------------
FROM python:3.13-slim
ENV PATH="/app/.venv/bin:${PATH}" \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    PYTHONUNBUFFERED=1
COPY --from=build /app/.venv /app/.venv
# Playwright's bundled Node needs libatomic1, which python:slim does not ship.
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 app
WORKDIR /app
USER app
ENTRYPOINT ["errand"]
CMD ["eval", "--backend", "playwright"]
