"""Primary forecast KPI cards."""

from __future__ import annotations

from html import escape
from typing import Any

import pandas as pd
import streamlit as st

from dashboard.utils.constants import AQI_COLOR_FALLBACKS
from dashboard.utils.formatting import (
    format_aqi,
    format_pm25,
    format_timestamp,
)


def _category_accent(category: str) -> str:
    return AQI_COLOR_FALLBACKS.get(category, "#38BDF8")


def render_metric_cards(
    *,
    summary: dict[str, Any],
    forecast_df: pd.DataFrame,
    timezone_name: str,
) -> None:
    """Render the four primary forecast summary cards with clean visual hierarchy."""

    if forecast_df.empty:
        return

    first_row = forecast_df.iloc[0]

    current_pm25 = format_pm25(first_row.get("predicted_pm25_ug_m3"))
    current_category = str(
        first_row.get("indicative_hourly_aqi_category", "Not available")
    )
    current_color = _category_accent(current_category)

    peak_pm25 = format_pm25(summary.get("maximum_predicted_pm25_ug_m3"))
    peak_time = format_timestamp(
        summary.get("peak_pm25_time_utc"),
        timezone_name=timezone_name,
        include_timezone=False,
    )

    worst_aqi_raw = summary.get("maximum_rolling_24h_aqi") or summary.get(
        "maximum_indicative_hourly_aqi"
    )
    worst_aqi = format_aqi(worst_aqi_raw)
    worst_category = str(summary.get("worst_aqi_category", "Not available"))
    worst_color = _category_accent(worst_category)

    active_alert_hours = int(summary.get("active_alert_hours", 0))
    alert_episodes = int(summary.get("alert_episode_count", 0))
    alert_accent = "#F87171" if active_alert_hours > 0 else "#4ADE80"
    alert_caption = (
        f"{alert_episodes} episode{'s' if alert_episodes != 1 else ''} expected"
        if active_alert_hours > 0
        else "No alert episodes expected"
    )

    st.html(
        f"""
        <div class="kpi-grid">
            <div class="kpi-card" style="--kpi-accent:{current_color};">
                <div class="kpi-label">Next-Hour PM2.5</div>
                <div class="kpi-value">{escape(current_pm25)}</div>
                <div class="kpi-foot">
                    <span class="kpi-pill" style="--pill-color:{current_color};">
                        {escape(current_category)}
                    </span>
                </div>
            </div>

            <div class="kpi-card" style="--kpi-accent:#38BDF8;">
                <div class="kpi-label">Peak Forecast PM2.5</div>
                <div class="kpi-value">{escape(peak_pm25)}</div>
                <div class="kpi-foot">Peak at {escape(peak_time)}</div>
            </div>

            <div class="kpi-card" style="--kpi-accent:{worst_color};">
                <div class="kpi-label">Peak Forecast AQI</div>
                <div class="kpi-value">{escape(worst_aqi)}</div>
                <div class="kpi-foot">
                    <span class="kpi-pill" style="--pill-color:{worst_color};">
                        {escape(worst_category)}
                    </span>
                </div>
            </div>

            <div class="kpi-card" style="--kpi-accent:{alert_accent};">
                <div class="kpi-label">Active Alert Hours</div>
                <div class="kpi-value">{active_alert_hours}h</div>
                <div class="kpi-foot">{escape(alert_caption)}</div>
            </div>
        </div>
        """
    )
