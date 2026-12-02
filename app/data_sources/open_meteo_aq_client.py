"""Open-Meteo Air Quality API client for resilient hourly PM2.5 fallback."""

from __future__ import annotations

import math
from datetime import UTC, datetime

import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from app.core.config import Settings, settings


class OpenMeteoAQClientError(RuntimeError):
    """Raised when Open-Meteo air quality data cannot be fetched or validated."""


def _create_retry_session(app_settings: Settings) -> requests.Session:
    """Create an HTTP session with bounded retries."""

    retry_policy = Retry(
        total=app_settings.request_retry_count,
        connect=app_settings.request_retry_count,
        read=app_settings.request_retry_count,
        status=app_settings.request_retry_count,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry_policy)
    session = requests.Session()
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


class OpenMeteoAirQualityClient:
    """Fetch recent hourly PM2.5 estimates from Open-Meteo Air Quality API."""

    def __init__(
        self,
        app_settings: Settings = settings,
        session: requests.Session | None = None,
    ) -> None:
        self.settings = app_settings
        self.session = session or _create_retry_session(app_settings)

    def fetch_recent_hourly_pm25(
        self,
        *,
        end_time: datetime | None = None,
        lookback_hours: int | None = None,
    ) -> pd.DataFrame:
        """
        Fetch recent hourly PM2.5 concentrations up to `end_time`.

        No API key is required. Future forecast hours beyond `end_time`
        are excluded so only observed/current-hour estimates enter history.
        """

        reference_end = end_time or datetime.now(UTC)
        if reference_end.tzinfo is None:
            raise OpenMeteoAQClientError("end_time must be timezone-aware.")

        requested_lookback = (
            lookback_hours or self.settings.requested_pm25_lookback_hours
        )
        if requested_lookback <= 0:
            raise OpenMeteoAQClientError("lookback_hours must be greater than zero.")

        past_days = max(2, min(92, math.ceil(requested_lookback / 24) + 1))

        params = {
            "latitude": self.settings.latitude,
            "longitude": self.settings.longitude,
            "hourly": "pm2_5",
            "past_days": past_days,
            "forecast_days": 1,
            "timezone": self.settings.timezone,
        }

        try:
            response = self.session.get(
                self.settings.open_meteo_air_quality_url,
                params=params,
                timeout=self.settings.request_timeout_seconds,
            )
        except requests.RequestException as exc:
            raise OpenMeteoAQClientError(
                "Open-Meteo Air Quality request failed before receiving a valid response."
            ) from exc

        if not response.ok:
            raise OpenMeteoAQClientError(
                "Open-Meteo Air Quality returned an unsuccessful response. "
                f"status={response.status_code}"
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise OpenMeteoAQClientError(
                "Open-Meteo Air Quality returned invalid JSON."
            ) from exc

        hourly = payload.get("hourly")
        if not isinstance(hourly, dict):
            raise OpenMeteoAQClientError(
                "Open-Meteo Air Quality response is missing hourly data."
            )

        times = hourly.get("time")
        pm25_values = hourly.get("pm2_5")
        if (
            not isinstance(times, list)
            or not isinstance(pm25_values, list)
            or len(times) != len(pm25_values)
            or not times
        ):
            raise OpenMeteoAQClientError(
                "Open-Meteo Air Quality hourly payload is empty or malformed."
            )

        df = pd.DataFrame(
            {
                "datetime_utc": pd.to_datetime(times, utc=True, errors="coerce"),
                "pm25_ug_m3_raw": pd.to_numeric(pm25_values, errors="coerce"),
            }
        )

        if df["datetime_utc"].isna().any():
            raise OpenMeteoAQClientError(
                "Open-Meteo Air Quality returned invalid timestamps."
            )

        cutoff_utc = pd.Timestamp(reference_end).tz_convert("UTC").floor("h")
        df = df.loc[df["datetime_utc"].le(cutoff_utc)].copy()

        df["pm25_zero_flag"] = df["pm25_ug_m3_raw"].eq(0)
        df["pm25_negative_flag"] = df["pm25_ug_m3_raw"].lt(0)
        df["pm25_ug_m3"] = df["pm25_ug_m3_raw"].mask(
            df["pm25_zero_flag"] | df["pm25_negative_flag"]
        )
        df["sensor_id"] = self.settings.openaq_sensor_id
        df["source_provider"] = "Open-Meteo Air Quality"

        df = (
            df.sort_values("datetime_utc")
            .drop_duplicates(subset=["datetime_utc"], keep="last")
            .reset_index(drop=True)
        )

        if df["pm25_ug_m3"].dropna().empty:
            raise OpenMeteoAQClientError(
                "Open-Meteo Air Quality returned no positive PM2.5 values."
            )

        return df
