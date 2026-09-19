#!/usr/bin/env bash
# Launch the MCP Inspector against this server in stdio mode.
#
# Usage: copy .env.example to .env, fill in your values, then:
#   ./run-inspector.sh
#
# Never commit a filled-in .env file.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

if [[ -f "${SCRIPT_DIR}/.env" ]]; then
  # shellcheck disable=SC1091
  set -a; source "${SCRIPT_DIR}/.env"; set +a
fi

: "${WORKPULSE_USERNAME:?Set WORKPULSE_USERNAME (in .env or the environment)}"
: "${WORKPULSE_PASSWORD:?Set WORKPULSE_PASSWORD (in .env or the environment)}"
export WORKPULSE_API_URL="${WORKPULSE_API_URL:-http://localhost:8080}"
export WORKPULSE_MCP_DATA_DIR="${WORKPULSE_MCP_DATA_DIR:-$HOME/.workpulse-mcp}"
export OCR_PIPELINE_URL="${OCR_PIPELINE_URL:-http://localhost:8000}"
export MCP_TRANSPORT="stdio"

npx @modelcontextprotocol/inspector python "${SCRIPT_DIR}/run_server.py"
