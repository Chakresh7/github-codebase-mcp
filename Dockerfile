# Hosted multi-user connector image (AUTH_MODE=github_oauth, TRANSPORT=http).
FROM python:3.12-slim

# FASTMCP_HOME holds OAuth proxy state (client registrations, encrypted user tokens):
# mount a persistent volume there. The platform's $PORT is honoured (8000 when unset).
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    FASTMCP_HOME=/data \
    AUTH_MODE=github_oauth \
    TRANSPORT=http \
    HTTP_HOST=0.0.0.0

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock* README.md ./
COPY src ./src
RUN uv sync --no-dev --frozen 2>/dev/null || uv sync --no-dev \
    && useradd --create-home --uid 10001 app \
    && mkdir -p /data && chown app:app /data

USER app
EXPOSE 8000
VOLUME ["/data"]
CMD ["/app/.venv/bin/github-mcp"]
