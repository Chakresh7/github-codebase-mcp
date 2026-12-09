#!/usr/bin/env sh
# Launch the MCP Inspector against this server (reads .env from the repo root).
set -eu
cd "$(dirname "$0")/.."
exec npx -y @modelcontextprotocol/inspector uv run github-mcp
