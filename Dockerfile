FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

RUN groupadd --gid 10001 airwet \
    && useradd --uid 10001 --gid airwet --create-home airwet

WORKDIR /app
RUN chown airwet:airwet /app

FROM base AS tooling

COPY --from=ghcr.io/astral-sh/uv:0.9.18 /uv /uvx /usr/local/bin/

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy

FROM tooling AS build

COPY pyproject.toml uv.lock ./

FROM build AS development

RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-install-project

COPY README.md input.example.json ./
COPY src/ src/
COPY tests/ tests/
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked

USER airwet
CMD ["python", "-m", "pytest"]

FROM build AS production-build

RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project

COPY README.md ./
COPY src/ src/
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-editable

FROM base AS production

COPY --from=production-build /opt/venv /opt/venv

USER airwet
CMD ["python", "-m", "airwet"]
