# syntax=docker/dockerfile:1.7

ARG UV_VERSION=0.11.32

FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

FROM python:3.12-slim-bookworm AS builder

COPY --from=uv /uv /uvx /bin/

ENV UV_LINK_MODE=copy \
    UV_NO_PROGRESS=1 \
    UV_PYTHON_DOWNLOADS=0 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY pyproject.toml uv.lock ./

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync \
    --locked \
    --no-default-groups \
    --group inference \
    --group dashboard \
    --no-install-project


FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH" \
    STREAMLIT_SERVER_ADDRESS="0.0.0.0" \
    STREAMLIT_SERVER_PORT="7860" \
    STREAMLIT_SERVER_HEADLESS="true" \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS="false" \
    FASTAPI_BASE_URL="http://127.0.0.1:8000/api/v1" \
    ARTIFACT_BACKEND="local" \
    FEATURE_STORE_BACKEND="local" \
    MODEL_REGISTRY_BACKEND="local" \
    MODEL_LOADING_MODE="LOCAL_ARTIFACT" \
    PEARLS_API_ENVIRONMENT="production" \
    PEARLS_API_PHASE_6_LATEST_DIRECTORY="/app/aqi/latest" \
    PEARLS_API_FORECAST_AGING_THRESHOLD_HOURS="7" \
    PEARLS_API_FORECAST_STALENESS_THRESHOLD_HOURS="13"

WORKDIR /app

RUN apt-get update \
    && apt-get install --yes --no-install-recommends ca-certificates libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 pearls \
    && useradd --system --uid 10001 --gid pearls --create-home --home-dir /home/pearls pearls \
    && mkdir -p \
        /app/aqi/latest \
        /app/aqi/runs \
        /app/inference/runs \
        /app/artifacts/repository \
        /app/reports/phase_10 \
        /app/models/registry_cache \
        /app/.cache/api/aqi/latest \
        /home/pearls/.streamlit

COPY --from=builder --chown=pearls:pearls /app/.venv /app/.venv
COPY --chown=pearls:pearls app /app/app
COPY --chown=pearls:pearls dashboard /app/dashboard
COPY --chown=pearls:pearls .streamlit /app/.streamlit
COPY --chown=pearls:pearls models/best_model.joblib models/model_feature_columns.json models/model_metadata.json /app/models/
COPY --chown=pearls:pearls aqi/latest /app/aqi/latest
COPY --chown=pearls:pearls data/processed/pearls_aqi_canonical_hourly.parquet /app/data/processed/pearls_aqi_canonical_hourly.parquet
COPY --chown=pearls:pearls scripts/start_hf_space.sh /app/scripts/start_hf_space.sh

RUN chmod +x /app/scripts/start_hf_space.sh \
    && chown -R pearls:pearls /app /home/pearls

USER pearls

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/live', timeout=3).read(); urllib.request.urlopen('http://127.0.0.1:7860/_stcore/health', timeout=3).read()"

CMD ["/app/scripts/start_hf_space.sh"]
