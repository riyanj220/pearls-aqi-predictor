#!/usr/bin/env bash
set -euo pipefail

export ARTIFACT_BACKEND="${ARTIFACT_BACKEND:-local}"
export FEATURE_STORE_BACKEND="${FEATURE_STORE_BACKEND:-local}"
export MODEL_REGISTRY_BACKEND="${MODEL_REGISTRY_BACKEND:-local}"
export MODEL_LOADING_MODE="${MODEL_LOADING_MODE:-LOCAL_ARTIFACT}"
export FASTAPI_BASE_URL="${FASTAPI_BASE_URL:-http://127.0.0.1:8000/api/v1}"
export PEARLS_API_PHASE_6_LATEST_DIRECTORY="${PEARLS_API_PHASE_6_LATEST_DIRECTORY:-/app/aqi/latest}"

uvicorn app.api.main:app \
  --host 127.0.0.1 \
  --port 8000 \
  --workers 1 \
  --no-access-log &
API_PID=$!

cleanup() {
  kill "${API_PID}" 2>/dev/null || true
}
trap cleanup EXIT

for _ in $(seq 1 30); do
  if python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/live', timeout=2).read()" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

# Background 6-hour forecast publication job (initial refresh on boot + periodic loop)
(
  sleep 3
  while true; do
    python -c "import urllib.request; req = urllib.request.Request('http://127.0.0.1:8000/api/v1/forecast/refresh', method='POST'); urllib.request.urlopen(req, timeout=60).read()" >/dev/null 2>&1 || true
    sleep 21600
  done
) &

exec streamlit run dashboard/app.py \
  --server.address=0.0.0.0 \
  --server.port=7860 \
  --server.headless=true \
  --browser.gatherUsageStats=false
