# Launch the MCP Inspector against this server (reads .env from the repo root).
Set-Location (Join-Path $PSScriptRoot "..")
npx -y @modelcontextprotocol/inspector uv run github-mcp
