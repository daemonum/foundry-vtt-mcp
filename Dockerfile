FROM ghcr.io/astral-sh/uv:0.12.10 AS uv

FROM python:3.14.7-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY --from=uv /uv /uvx /bin/

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY src ./src

RUN uv sync --frozen --no-dev --no-editable \
    && groupadd --gid 10001 foundry-mcp \
    && useradd --uid 10001 --gid 10001 --no-create-home foundry-mcp \
    && chown -R 10001:10001 /app

USER 10001:10001

EXPOSE 8000

CMD ["/app/.venv/bin/foundry-mcp"]
