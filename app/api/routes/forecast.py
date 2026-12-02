"""Forecast retrieval, refresh, and historical replay endpoints."""

from __future__ import annotations

import threading

from fastapi import APIRouter, Query

from app.api.dependencies import (
    ArtifactBundleDependency,
    RepositoryDependency,
    SettingsDependency,
)
from app.api.errors import APIServiceError
from app.api.schemas.common import (
    AlertLevel,
    AQICategory,
    FreshnessStatus,
)
from app.api.schemas.forecast import (
    CompleteForecastResponse,
    ForecastRefreshResponse,
    ForecastSummaryResponse,
    HourlyForecastResponse,
    ReplayForecastResponse,
    ReplayOptionsResponse,
    ReplayRequest,
)
from app.api.services.alert_service import AlertService
from app.api.services.artifact_repository import (
    ArtifactBundle,
    ArtifactFreshness,
)
from app.api.services.forecast_service import (
    ForecastService,
)

router = APIRouter(
    prefix="/forecast",
    tags=["Forecast"],
)

_REFRESH_LOCK = threading.Lock()


@router.get(
    "",
    response_model=CompleteForecastResponse,
    summary="Get the complete 72-hour forecast",
)
def get_complete_forecast(
    settings: SettingsDependency,
    bundle: ArtifactBundleDependency,
) -> CompleteForecastResponse:
    """Return the complete dashboard-oriented forecast."""

    return ForecastService(settings=settings).build_complete_forecast(bundle)


@router.get(
    "/hourly",
    response_model=HourlyForecastResponse,
    summary="Get filterable hourly forecasts",
)
def get_hourly_forecast(
    settings: SettingsDependency,
    bundle: ArtifactBundleDependency,
    minimum_horizon: int | None = Query(
        default=None,
        ge=1,
        le=72,
    ),
    maximum_horizon: int | None = Query(
        default=None,
        ge=1,
        le=72,
    ),
    category: AQICategory | None = Query(
        default=None,
    ),
    alert_level: AlertLevel | None = Query(
        default=None,
    ),
    alerts_only: bool = Query(
        default=False,
    ),
) -> HourlyForecastResponse:
    """Filter the 72-hour forecast by horizon, category, or alert."""

    return ForecastService(settings=settings).filter_hourly(
        bundle=bundle,
        minimum_horizon=minimum_horizon,
        maximum_horizon=maximum_horizon,
        category=category,
        alert_level=alert_level,
        alerts_only=alerts_only,
    )


@router.get(
    "/summary",
    response_model=ForecastSummaryResponse,
    summary="Get the forecast summary",
)
def get_forecast_summary(
    settings: SettingsDependency,
    bundle: ArtifactBundleDependency,
) -> ForecastSummaryResponse:
    """Return a compact public forecast summary."""

    return ForecastService(settings=settings).build_summary(bundle)


@router.post(
    "/refresh",
    response_model=ForecastRefreshResponse,
    summary="Run live forecast publication and refresh latest artifacts",
)
def refresh_live_forecast(
    settings: SettingsDependency,
    repository: RepositoryDependency,
) -> ForecastRefreshResponse:
    """Execute live inference + AQI pipeline on demand and reload artifacts."""

    try:
        from app.pipelines.publish_forecast import (
            ForecastPublicationError,
            run_forecast_publication,
        )
    except ImportError as exc:
        raise APIServiceError(
            status_code=501,
            code="INFERENCE_RUNTIME_UNAVAILABLE",
            message="On-demand inference dependencies are not installed in this runtime.",
        ) from exc

    with _REFRESH_LOCK:
        try:
            report = run_forecast_publication()
        except ForecastPublicationError as exc:
            raise APIServiceError(
                status_code=502,
                code="FORECAST_REFRESH_FAILED",
                message=str(exc),
            ) from exc

        repository.clear_cache()
        bundle = repository.load_latest(force_reload=True)

    complete_forecast = ForecastService(settings=settings).build_complete_forecast(
        bundle
    )
    input_quality = bundle.metadata.get("input_quality", {})
    pm25_source_status = (
        str(input_quality.get("pm25_source_status", "LIVE"))
        if isinstance(input_quality, dict)
        else "LIVE"
    )

    return ForecastRefreshResponse(
        status=str(report.get("status", "FORECAST_PUBLICATION_COMPLETED")),
        phase_6_run_id=bundle.phase_6_run_id,
        source_phase_5_run_id=bundle.source_phase_5_run_id,
        pm25_source_status=pm25_source_status,
        generated_at_utc=bundle.generated_at_utc,
        forecast=complete_forecast,
    )


@router.get(
    "/replay/options",
    response_model=ReplayOptionsResponse,
    summary="Get historical replay date bounds and curated scenarios",
)
def get_replay_options() -> ReplayOptionsResponse:
    """Return available historical archive bounds and preset windows."""

    try:
        from app.data_sources.historical_replay import (
            HistoricalReplayError,
            get_replay_catalog,
        )
    except ImportError as exc:
        raise APIServiceError(
            status_code=501,
            code="REPLAY_RUNTIME_UNAVAILABLE",
            message="Historical replay dependencies are not available.",
        ) from exc

    try:
        catalog = get_replay_catalog()
    except HistoricalReplayError as exc:
        raise APIServiceError(
            status_code=404,
            code="REPLAY_ARCHIVE_UNAVAILABLE",
            message=str(exc),
        ) from exc

    return ReplayOptionsResponse(**catalog)


@router.post(
    "/replay",
    response_model=ReplayForecastResponse,
    summary="Run the model on a historical 72-hour window",
)
def run_replay_forecast(
    request: ReplayRequest,
    settings: SettingsDependency,
) -> ReplayForecastResponse:
    """Run hybrid XGBoost + persistence inference on a historical canonical window."""

    try:
        from app.pipelines.replay_inference import (
            ReplayInferenceError,
            run_historical_replay,
        )
    except ImportError as exc:
        raise APIServiceError(
            status_code=501,
            code="REPLAY_RUNTIME_UNAVAILABLE",
            message="Historical replay model dependencies are not installed.",
        ) from exc

    try:
        replay_result = run_historical_replay(
            reference_time_utc=request.reference_time_utc,
            preset=request.preset,
        )
    except ReplayInferenceError as exc:
        raise APIServiceError(
            status_code=400,
            code="REPLAY_FAILED",
            message=str(exc),
        ) from exc

    generated_at = replay_result["generated_at_utc"]
    bundle = ArtifactBundle(
        forecast_df=replay_result["forecast_df"],
        alert_episodes=replay_result["alert_episodes"],
        summary=replay_result["summary"],
        metadata=replay_result["metadata"],
        validation_report=replay_result["validation_report"],
        phase_6_run_id=replay_result["phase_6_run_id"],
        source_phase_5_run_id=replay_result["source_phase_5_run_id"],
        generated_at_utc=generated_at,
        loaded_at_utc=generated_at,
        freshness=ArtifactFreshness(
            generated_at_utc=generated_at,
            age_minutes=0.0,
            age_hours=0.0,
            status=FreshnessStatus.FRESH,
        ),
    )

    forecast_response = ForecastService(settings=settings).build_complete_forecast(
        bundle
    )
    alerts_response = AlertService(settings=settings).build_collection(bundle=bundle)

    return ReplayForecastResponse(
        reference_time_utc=replay_result["reference_time_utc"],
        forecast=forecast_response,
        alerts=alerts_response,
        actual_observations=replay_result["actual_observations"],
        evaluation=replay_result["evaluation"],
    )
