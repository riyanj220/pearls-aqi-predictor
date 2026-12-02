"""In-memory historical replay inference using the canonical archive."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import numpy as np
import pandas as pd

from app.alerts.aqi_alerts import add_aqi_alerts, build_alert_episodes
from app.aqi.config import AQI_STANDARD_NAME, AQI_STANDARD_VERSION
from app.aqi.forecast_enrichment import enrich_forecast_with_aqi
from app.core.config import settings
from app.data.pm25_gap_policy import recover_short_pm25_gaps
from app.data.validation import select_latest_safe_reference_time
from app.data_sources.historical_replay import (
    HistoricalReplayError,
    get_replay_catalog,
    resolve_replay_reference_time,
    slice_replay_inputs,
)
from app.features.live_feature_builder import (
    build_feature_rows,
    build_reference_feature_table,
    build_target_weather_feature_table,
)
from app.inference.predictor import (
    generate_hybrid_predictions,
    load_model_artifacts,
    validate_feature_matrix,
)
from app.pipelines.hourly_features import build_recent_canonical_window


class ReplayInferenceError(RuntimeError):
    """Raised when historical replay inference cannot complete."""


def run_historical_replay(
    *,
    reference_time_utc: str | pd.Timestamp | None = None,
    preset: str | None = None,
) -> dict[str, Any]:
    """
    Execute the hybrid forecasting + AQI + alert pipeline on a historical window.

    Does not overwrite `aqi/latest/` so live artifacts remain isolated.
    """

    try:
        resolved_ref = resolve_replay_reference_time(
            reference_time_utc=reference_time_utc,
            preset=preset,
        )
        pm25_df, weather_df, actual_future_df = slice_replay_inputs(resolved_ref)
    except HistoricalReplayError as exc:
        raise ReplayInferenceError(str(exc)) from exc

    pm25_recovery = recover_short_pm25_gaps(pm25_df)
    recovered_pm25_df = pm25_recovery.dataframe

    selection = select_latest_safe_reference_time(
        recovered_pm25_df,
        weather_df,
        as_of_time=resolved_ref,
    )
    if not selection.is_ready or selection.selected_reference_time is None:
        raise ReplayInferenceError(
            f"Historical window at {resolved_ref.isoformat()} is not ready: "
            f"{selection.status} ({selection.message})"
        )

    reference_time = selection.selected_reference_time
    model_artifacts = load_model_artifacts()

    canonical_df = build_recent_canonical_window(
        pm25_df=recovered_pm25_df,
        weather_df=weather_df,
    )
    reference_features = build_reference_feature_table(
        canonical_hourly_df=canonical_df,
    )
    target_weather_features = build_target_weather_feature_table(
        canonical_hourly_df=weather_df,
    )
    feature_table = build_feature_rows(
        reference_feature_df=reference_features,
        target_weather_feature_df=target_weather_features,
        reference_times=[reference_time],
        forecast_horizons=list(range(1, settings.forecast_horizon_hours + 1)),
        model_feature_columns=model_artifacts.feature_columns,
    )
    validate_feature_matrix(feature_table, model_artifacts)
    predictions = generate_hybrid_predictions(feature_table, model_artifacts)

    now_utc = datetime.now(UTC)
    run_suffix = uuid4().hex[:8]
    phase_5_run_id = f"{now_utc.strftime('%Y%m%dT%H%M%SZ')}_replay_{run_suffix}"
    phase_6_run_id = f"{now_utc.strftime('%Y%m%dT%H%M%SZ')}_aqi_replay_{run_suffix}"

    predictions["pipeline_run_id"] = phase_5_run_id
    predictions["prediction_generated_at_utc"] = now_utc.isoformat()
    predictions["reference_time"] = reference_time
    predictions["target_time"] = reference_time + pd.to_timedelta(
        predictions["forecast_horizon_hours"], unit="h"
    )
    predictions["location_name"] = settings.location_name
    predictions["sensor_id"] = settings.openaq_sensor_id
    predictions["selected_strategy"] = "hybrid"

    pm25_history_df = recovered_pm25_df.loc[
        recovered_pm25_df["datetime_utc"].le(reference_time)
    ].copy()

    enriched_df = enrich_forecast_with_aqi(
        forecast_df=predictions,
        observed_pm25_df=pm25_history_df,
    )
    alerted_df = add_aqi_alerts(enriched_df)
    alert_episodes_df = build_alert_episodes(alerted_df)

    maximum_alert_row = alerted_df.loc[alerted_df["alert_rank"].idxmax()]
    maximum_rolling_row = alerted_df.loc[
        alerted_df["rolling_24h_pm25_aqi"].astype(float).idxmax()
    ]

    summary = {
        "phase_6_run_id": phase_6_run_id,
        "source_phase_5_run_id": phase_5_run_id,
        "generated_at_utc": now_utc.isoformat(),
        "input_quality_status": "GOOD",
        "status": "COMPLETED",
        "forecast_rows": len(alerted_df),
        "reference_time": reference_time.isoformat(),
        "forecast_start": alerted_df["target_time"].min().isoformat(),
        "forecast_end": alerted_df["target_time"].max().isoformat(),
        "minimum_predicted_pm25": float(alerted_df["predicted_pm25_ug_m3"].min()),
        "maximum_predicted_pm25": float(alerted_df["predicted_pm25_ug_m3"].max()),
        "maximum_indicative_hourly_aqi": int(
            alerted_df["indicative_hourly_pm25_aqi"].max()
        ),
        "maximum_rolling_24h_aqi": int(maximum_rolling_row["rolling_24h_pm25_aqi"]),
        "maximum_rolling_24h_category": str(
            maximum_rolling_row["rolling_24h_aqi_category"]
        ),
        "maximum_alert_level": str(maximum_alert_row["alert_level"]),
        "maximum_alert_rank": int(maximum_alert_row["alert_rank"]),
        "active_alert_rows": int(alerted_df["alert_is_active"].sum()),
        "alert_episode_count": len(alert_episodes_df),
        "hourly_fallback_rows": int(alerted_df["alert_used_hourly_fallback"].sum()),
    }

    metadata = {
        "phase_6_run_id": phase_6_run_id,
        "source_phase_5_run_id": phase_5_run_id,
        "generated_at_utc": now_utc.isoformat(),
        "input_quality": {
            "status": "GOOD",
            "pm25_source_status": "HISTORICAL_REPLAY",
            "source_label": "Canonical Historical Archive (OpenAQ + Open-Meteo)",
        },
        "project": {
            "name": settings.project_name,
            "location": settings.location_name,
            "sensor_id": settings.openaq_sensor_id,
        },
        "aqi_standard": {
            "name": AQI_STANDARD_NAME,
            "version": AQI_STANDARD_VERSION,
            "pollutant": "PM2.5",
            "unit": "µg/m³",
        },
    }

    validation_report = {
        "status": "AQI_ALERT_PIPELINE_APPROVED_WITH_LIMITATIONS",
        "phase_6_run_id": phase_6_run_id,
        "source_phase_5_run_id": phase_5_run_id,
        "limitations": [
            f"Historical replay anchored at {reference_time.isoformat()}.",
            "Uses recorded canonical archive observations and weather for evaluation.",
        ],
    }

    merged_eval = alerted_df[["target_time", "predicted_pm25_ug_m3"]].merge(
        actual_future_df,
        left_on="target_time",
        right_on="datetime_utc",
        how="left",
    )
    valid_eval = merged_eval.dropna(subset=["pm25_ug_m3"])
    evaluation: dict[str, Any] = {"available": False}
    if not valid_eval.empty:
        errors = (
            valid_eval["predicted_pm25_ug_m3"].astype(float)
            - valid_eval["pm25_ug_m3"].astype(float)
        )
        evaluation = {
            "available": True,
            "matched_hours": int(len(valid_eval)),
            "mae": round(float(errors.abs().mean()), 2),
            "rmse": round(float(np.sqrt((errors**2).mean())), 2),
            "bias": round(float(errors.mean()), 2),
            "actual_mean_pm25": round(float(valid_eval["pm25_ug_m3"].mean()), 2),
            "actual_max_pm25": round(float(valid_eval["pm25_ug_m3"].max()), 2),
        }

    actual_observations = [
        {
            "target_time_utc": pd.Timestamp(row["datetime_utc"]).isoformat(),
            "actual_pm25_ug_m3": round(float(row["pm25_ug_m3"]), 3),
        }
        for _, row in actual_future_df.dropna(subset=["pm25_ug_m3"]).iterrows()
    ]

    return {
        "forecast_df": alerted_df,
        "alert_episodes": alert_episodes_df.to_dict(orient="records"),
        "summary": summary,
        "metadata": metadata,
        "validation_report": validation_report,
        "phase_6_run_id": phase_6_run_id,
        "source_phase_5_run_id": phase_5_run_id,
        "generated_at_utc": now_utc,
        "reference_time_utc": reference_time,
        "actual_observations": actual_observations,
        "evaluation": evaluation,
        "catalog": get_replay_catalog(),
    }
