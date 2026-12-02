"""Historical replay loader using the committed canonical hourly archive."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import pandas as pd

from app.core.config import PROJECT_ROOT, Settings, settings
from app.data_sources.open_meteo_client import OPEN_METEO_HOURLY_VARIABLES


class HistoricalReplayError(RuntimeError):
    """Raised when historical replay inputs cannot be loaded or sliced."""


CANONICAL_PARQUET_PATH = (
    PROJECT_ROOT / "data" / "processed" / "pearls_aqi_canonical_hourly.parquet"
)
CANONICAL_CSV_PATH = (
    PROJECT_ROOT / "data" / "processed" / "pearls_aqi_canonical_hourly.csv"
)


@dataclass(frozen=True)
class ReplayPreset:
    """Curated historical scenario for interactive replay."""

    key: str
    label: str
    description: str
    reference_time_utc: str
    reference_pm25_ug_m3: float
    observed_72h_max_pm25_ug_m3: float
    observed_72h_mean_pm25_ug_m3: float


@lru_cache(maxsize=2)
def load_canonical_archive(
    parquet_path: Path = CANONICAL_PARQUET_PATH,
    csv_path: Path = CANONICAL_CSV_PATH,
) -> pd.DataFrame:
    """Load and normalize the 1-year canonical hourly dataset."""

    if parquet_path.exists():
        df = pd.read_parquet(parquet_path)
    elif csv_path.exists():
        df = pd.read_csv(csv_path)
    else:
        raise HistoricalReplayError(
            "Historical canonical archive is not present in data/processed/."
        )

    result = df.copy()
    result["datetime_utc"] = pd.to_datetime(
        result["datetime_utc"],
        utc=True,
        errors="raise",
    )
    result = (
        result.sort_values("datetime_utc")
        .drop_duplicates(subset=["datetime_utc"], keep="last")
        .reset_index(drop=True)
    )
    return result


def compute_valid_replay_windows(
    archive_df: pd.DataFrame,
    *,
    app_settings: Settings = settings,
) -> pd.DataFrame:
    """Return subset of rows eligible as full 72-hour replay reference times."""

    history_hours = app_settings.minimum_pm25_history_hours + 1
    horizon_hours = app_settings.forecast_horizon_hours

    timeline = pd.date_range(
        start=archive_df["datetime_utc"].min(),
        end=archive_df["datetime_utc"].max(),
        freq="h",
        tz="UTC",
    )
    indexed = archive_df.set_index("datetime_utc").reindex(timeline)

    pm25_valid = indexed["pm25_ug_m3"].gt(0).fillna(False)
    hist_ok = pm25_valid.rolling(history_hours).sum().eq(history_hours)

    weather_complete = indexed[list(OPEN_METEO_HOURLY_VARIABLES)].notna().all(axis=1)
    # Require weather at reference time and all 72 future hours.
    fut_weather_ok = (
        weather_complete.rolling(horizon_hours + 1)
        .sum()
        .shift(-horizon_hours)
        .eq(horizon_hours + 1)
    )
    fut_pm25_ok = (
        pm25_valid.rolling(horizon_hours).sum().shift(-horizon_hours).eq(horizon_hours)
    )

    indexed["roll72_max_pm25"] = (
        indexed["pm25_ug_m3"].rolling(horizon_hours).max().shift(-horizon_hours)
    )
    indexed["roll72_mean_pm25"] = (
        indexed["pm25_ug_m3"].rolling(horizon_hours).mean().shift(-horizon_hours)
    )

    valid_mask = hist_ok & fut_weather_ok & fut_pm25_ok
    valid_df = indexed.loc[valid_mask].copy()
    valid_df["datetime_utc"] = valid_df.index
    return valid_df.reset_index(drop=True)


@lru_cache(maxsize=1)
def get_replay_catalog() -> dict[str, Any]:
    """Return valid date bounds and curated replay presets."""

    archive_df = load_canonical_archive()
    valid_df = compute_valid_replay_windows(archive_df)
    if valid_df.empty:
        raise HistoricalReplayError(
            "No valid 72-hour replay windows found in canonical archive."
        )

    peak_row = valid_df.loc[valid_df["roll72_max_pm25"].idxmax()]
    clean_row = valid_df.loc[valid_df["roll72_mean_pm25"].idxmin()]
    moderate_idx = (valid_df["roll72_mean_pm25"] - 35.0).abs().idxmin()
    moderate_row = valid_df.loc[moderate_idx]
    latest_row = valid_df.iloc[-1]

    def _to_preset(
        key: str,
        label: str,
        description: str,
        row: pd.Series,
    ) -> ReplayPreset:
        return ReplayPreset(
            key=key,
            label=label,
            description=description,
            reference_time_utc=pd.Timestamp(row["datetime_utc"]).isoformat(),
            reference_pm25_ug_m3=round(float(row["pm25_ug_m3"]), 2),
            observed_72h_max_pm25_ug_m3=round(float(row["roll72_max_pm25"]), 2),
            observed_72h_mean_pm25_ug_m3=round(float(row["roll72_mean_pm25"]), 2),
        )

    presets = [
        _to_preset(
            "peak_smog",
            "Peak Winter Smog (Jan 2026)",
            "Severe air-quality episode with PM2.5 exceeding 500 µg/m³.",
            peak_row,
        ),
        _to_preset(
            "moderate_transition",
            "Moderate Urban Day (Mar 2026)",
            "Typical spring transition with moderate-to-USG fluctuations.",
            moderate_row,
        ),
        _to_preset(
            "clean_monsoon",
            "Clean Monsoon Breeze (Aug 2025)",
            "Low coastal PM2.5 conditions during summer monsoon winds.",
            clean_row,
        ),
        _to_preset(
            "latest_archive",
            "Latest Canonical Window (Jul 2026)",
            "Most recent complete 72-hour validation window in the archive.",
            latest_row,
        ),
    ]

    return {
        "min_reference_time_utc": pd.Timestamp(
            valid_df["datetime_utc"].min()
        ).isoformat(),
        "max_reference_time_utc": pd.Timestamp(
            valid_df["datetime_utc"].max()
        ).isoformat(),
        "total_valid_windows": int(len(valid_df)),
        "presets": [
            {
                "key": p.key,
                "label": p.label,
                "description": p.description,
                "reference_time_utc": p.reference_time_utc,
                "reference_pm25_ug_m3": p.reference_pm25_ug_m3,
                "observed_72h_max_pm25_ug_m3": p.observed_72h_max_pm25_ug_m3,
                "observed_72h_mean_pm25_ug_m3": p.observed_72h_mean_pm25_ug_m3,
            }
            for p in presets
        ],
    }


def resolve_replay_reference_time(
    *,
    reference_time_utc: str | pd.Timestamp | None = None,
    preset: str | None = None,
) -> pd.Timestamp:
    """Resolve a requested preset or timestamp to the nearest valid UTC hour."""

    catalog = get_replay_catalog()

    if preset:
        for item in catalog["presets"]:
            if item["key"] == preset:
                return pd.Timestamp(item["reference_time_utc"]).tz_convert("UTC")
        raise HistoricalReplayError(f"Unknown replay preset: {preset!r}")

    archive_df = load_canonical_archive()
    valid_df = compute_valid_replay_windows(archive_df)

    if reference_time_utc is None:
        return pd.Timestamp(valid_df["datetime_utc"].iloc[-1]).tz_convert("UTC")

    requested = pd.Timestamp(reference_time_utc)
    if requested.tzinfo is None:
        requested = requested.tz_localize("UTC")
    else:
        requested = requested.tz_convert("UTC")
    requested = requested.floor("h")

    exact = valid_df.loc[valid_df["datetime_utc"].eq(requested)]
    if not exact.empty:
        return requested

    # Snap to nearest valid timestamp within 48 hours if user picked a boundary/gap hour.
    deltas = (valid_df["datetime_utc"] - requested).abs()
    nearest_idx = deltas.idxmin()
    if deltas.loc[nearest_idx] <= pd.Timedelta(hours=48):
        return pd.Timestamp(valid_df.loc[nearest_idx, "datetime_utc"]).tz_convert(
            "UTC"
        )

    raise HistoricalReplayError(
        f"Requested timestamp {requested.isoformat()} is outside available archive bounds "
        f"({catalog['min_reference_time_utc']} to {catalog['max_reference_time_utc']})."
    )


def slice_replay_inputs(
    reference_time: pd.Timestamp,
    *,
    app_settings: Settings = settings,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """
    Slice PM2.5 history, weather inputs, and actual future PM2.5 for one reference time.
    """

    archive_df = load_canonical_archive()
    ref_utc = pd.Timestamp(reference_time).tz_convert("UTC").floor("h")

    history_start = ref_utc - pd.Timedelta(
        hours=app_settings.requested_pm25_lookback_hours
    )
    future_end = ref_utc + pd.Timedelta(hours=app_settings.forecast_horizon_hours)

    pm25_df = archive_df.loc[
        archive_df["datetime_utc"].ge(history_start)
        & archive_df["datetime_utc"].le(ref_utc),
        ["datetime_utc", "pm25_ug_m3"],
    ].copy()
    pm25_df = pm25_df.dropna(subset=["pm25_ug_m3"]).reset_index(drop=True)

    weather_cols = ["datetime_utc", *OPEN_METEO_HOURLY_VARIABLES]
    weather_df = (
        archive_df.loc[
            archive_df["datetime_utc"].ge(history_start)
            & archive_df["datetime_utc"].le(future_end),
            weather_cols,
        ]
        .copy()
        .reset_index(drop=True)
    )

    actual_future_df = (
        archive_df.loc[
            archive_df["datetime_utc"].gt(ref_utc)
            & archive_df["datetime_utc"].le(future_end),
            ["datetime_utc", "pm25_ug_m3"],
        ]
        .copy()
        .reset_index(drop=True)
    )

    return pm25_df, weather_df, actual_future_df
