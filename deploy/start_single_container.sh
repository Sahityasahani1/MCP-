#!/usr/bin/env bash
set -euo pipefail

export PORT="${PORT:-7860}"
export ENVIRONMENT="${ENVIRONMENT:-production}"
export AUTH_ENABLED="${AUTH_ENABLED:-true}"
export ALLOW_DEV_OAUTH="${ALLOW_DEV_OAUTH:-false}"
export DEMO_MODE="${DEMO_MODE:-false}"
export DATA_RAW_DIR="${DATA_RAW_DIR:-/app/data/raw}"
export DATA_PROCESSED_DIR="${DATA_PROCESSED_DIR:-/app/processed_data}"
export PYTHONPATH="/app:/app/backend:/app/mcp_server"

mkdir -p /app/data/raw /app/data/sessions /app/data/cache /app/processed_data

# Auto-detect public URL when running on Hugging Face Spaces, Render, or Railway
if [ -z "${APP_BASE_URL:-}" ]; then
  if [ -n "${SPACE_HOST:-}" ]; then
    export APP_BASE_URL="https://${SPACE_HOST}"
  elif [ -n "${RENDER_EXTERNAL_URL:-}" ]; then
    export APP_BASE_URL="${RENDER_EXTERNAL_URL}"
  elif [ -n "${RAILWAY_PUBLIC_DOMAIN:-}" ]; then
    export APP_BASE_URL="https://${RAILWAY_PUBLIC_DOMAIN}"
  else
    export APP_BASE_URL="http://localhost:${PORT}"
  fi
fi

export BACKEND_BASE_URL="${BACKEND_BASE_URL:-${APP_BASE_URL}}"
if [ -z "${CORS_ALLOWED_ORIGINS:-}" ]; then
  export CORS_ALLOWED_ORIGINS="${APP_BASE_URL}"
fi

# Generate and persist strong container-local secrets if operator only supplied LLM keys
JWT_FILE="/app/data/sessions/.jwt_secret"
API_FILE="/app/data/sessions/.api_auth_key"

if [ -z "${JWT_SECRET_KEY:-}" ] || [ "${JWT_SECRET_KEY}" = "amra-jwt-production-secret-key-2026-v2" ]; then
  if [ -f "${JWT_FILE}" ]; then
    JWT_SECRET_KEY="$(cat "${JWT_FILE}")"
  else
    JWT_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
    printf '%s' "${JWT_SECRET_KEY}" > "${JWT_FILE}"
    chmod 600 "${JWT_FILE}"
  fi
  export JWT_SECRET_KEY
fi

if [ -z "${API_AUTH_KEY:-}" ] || [ "${API_AUTH_KEY}" = "amra-secret-key-2026" ]; then
  if [ -f "${API_FILE}" ]; then
    API_AUTH_KEY="$(cat "${API_FILE}")"
  else
    API_AUTH_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
    printf '%s' "${API_AUTH_KEY}" > "${API_FILE}"
    chmod 600 "${API_FILE}"
  fi
  export API_AUTH_KEY
fi

echo "[amra-single] Starting FastAPI backend on 127.0.0.1:8000 (APP_BASE_URL=${APP_BASE_URL})..."
python3 -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 &
BACKEND_PID=$!

cleanup() {
  echo "[amra-single] Shutting down..."
  kill "${BACKEND_PID}" 2>/dev/null || true
}
trap cleanup INT TERM EXIT

for _i in $(seq 1 40); do
  if curl -fsS http://127.0.0.1:8000/api/health >/dev/null 2>&1; then
    echo "[amra-single] Backend healthy."
    break
  fi
  if ! kill -0 "${BACKEND_PID}" 2>/dev/null; then
    echo "[amra-single] ERROR: Backend exited during startup." >&2
    wait "${BACKEND_PID}" || true
    exit 1
  fi
  sleep 1
done

echo "[amra-single] Starting Next.js frontend on 0.0.0.0:${PORT}..."
cd /app/frontend
exec node /app/frontend/node_modules/next/dist/bin/next start -H 0.0.0.0 -p "${PORT}"
