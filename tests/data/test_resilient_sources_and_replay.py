"""Tests for Open-Meteo Air Quality fallback and historical replay."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pandas as pd
import pytest

from app.core.config import Settings
from app.data_sources.historical_replay import (
    get_replay_catalog,
    slice_replay_inputs,
)
from app.data_sources.open_meteo_aq_client import (
    OpenMeteoAirQualityClient,
    OpenMeteoAQClientError,
)
from app.pipelines.replay_inference import run_historical_replay


class FakeResponse:
    """Minimal requests.Response mock."""

    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 400

    def json(self) -> dict[str, Any]:
        return self._payload


class FakeSession:
    """Minimal requests.Session mock."""

    def __init__(self, response: FakeResponse) -> None:
        self._response = response

    def get(self, *_: Any, **__: Any) -> FakeResponse:
        return self._response


def test_open_meteo_aq_client_parses_and_filters_future() -> None:
    """Client should parse hourly pm2_5 and drop future hours beyond end_time."""

    end_time = datetime(2026, 12, 2, 10, 30, tzinfo=UTC)
    times = [
        "2026-12-02T08:00",
        "2026-12-02T09:00",
        "2026-12-02T10:00",
        "2026-12-02T11:00",  # future relative to 10:30 UTC
    ]
    payload = {"hourly": {"time": times, "pm2_5": [24.5, 0.0, 31.2, 40.0]}}
    client = OpenMeteoAirQualityClient(
        app_settings=Settings(),
        session=FakeSession(FakeResponse(payload)),  # type: ignore[arg-type]
    )

    df = client.fetch_recent_hourly_pm25(end_time=end_time, lookback_hours=24)

    assert len(df) == 3
    assert df["datetime_utc"].max() == pd.Timestamp("2026-12-02T10:00:00Z")
    assert pd.isna(df.loc[df["datetime_utc"].eq("2026-12-02T09:00:00Z"), "pm25_ug_m3"].iloc[0])
    assert df.loc[df["datetime_utc"].eq("2026-12-02T10:00:00Z"), "pm25_ug_m3"].iloc[0] == 31.2


def test_open_meteo_aq_client_raises_on_http_error() -> None:
    """Unsuccessful HTTP responses should raise OpenMeteoAQClientError."""

    client = OpenMeteoAirQualityClient(
        app_settings=Settings(),
        session=FakeSession(FakeResponse({}, status_code=503)),  # type: ignore[arg-type]
    )

    with pytest.raises(OpenMeteoAQClientError):
        client.fetch_recent_hourly_pm25()


def test_replay_catalog_and_inference_peak_smog() -> None:
    """Historical replay should produce 72 enriched rows and evaluation metrics."""

    catalog = get_replay_catalog()
    assert catalog["total_valid_windows"] > 100
    preset_keys = {item["key"] for item in catalog["presets"]}
    assert {"peak_smog", "moderate_transition", "clean_monsoon", "latest_archive"} <= preset_keys

    result = run_historical_replay(preset="peak_smog")

    assert len(result["forecast_df"]) == 72
    assert len(result["actual_observations"]) == 72
    assert result["evaluation"]["available"] is True
    assert result["evaluation"]["mae"] >= 0
    assert result["summary"]["active_alert_rows"] > 0


def test_slice_replay_inputs_completeness() -> None:
    """Replay slice should return complete weather and history windows."""

    catalog = get_replay_catalog()
    ref_time = pd.Timestamp(catalog["presets"][0]["reference_time_utc"])
    pm25_df, weather_df, actual_df = slice_replay_inputs(ref_time)

    assert not pm25_df.empty
    assert pm25_df["datetime_utc"].max() == ref_time
    assert len(actual_df) == 72
    assert len(weather_df) >= 96
