"""Primary forecast dashboard page."""

from __future__ import annotations

from datetime import UTC, datetime, time as dt_time
from html import escape
from typing import Any

import pandas as pd
import streamlit as st

from dashboard.components import (
    PLOT_CONFIG,
    build_category_timeline,
    build_indicative_aqi_chart,
    build_pm25_chart,
    build_rolling_aqi_chart,
    render_api_error,
    render_dashboard_header,
    render_empty_forecast,
    render_forecast_status_notice,
    render_metric_cards,
    render_no_rolling_aqi,
)
from dashboard.components.theme import (
    apply_dashboard_theme,
)
from dashboard.config import (
    get_dashboard_settings,
)
from dashboard.services.api_client import (
    DashboardAPIError,
    FastAPIClient,
    cached_forecast,
    cached_readiness,
    cached_replay_options,
    clear_dashboard_api_cache,
)
from dashboard.utils.constants import (
    ALERT_LEVELS,
    AQI_CATEGORIES,
    FORECAST_RANGES,
    SUPPORTED_TIMEZONES,
)
from dashboard.utils.data import (
    DashboardDataError,
    add_display_timezone,
    filter_hourly_forecast,
    prepare_hourly_forecast,
)
from dashboard.utils.formatting import (
    format_aqi,
    format_boolean_status,
    format_pm25,
    format_timestamp,
    utc_now,
)


def _render_sidebar() -> dict[str, Any]:
    """Render and return forecast display and mode controls."""

    st.sidebar.markdown(
        """
        <div class="sidebar-section-label">
            FORECAST MODE
        </div>
        <div class="sidebar-section-title">
            Source &amp; display
        </div>
        """,
        unsafe_allow_html=True,
    )

    data_mode = st.sidebar.radio(
        "Data mode",
        options=["Live Forecast", "Historical Replay"],
        index=0,
        horizontal=True,
        key="forecast_data_mode",
    )

    replay_selection: dict[str, Any] = {
        "preset": None,
        "reference_time_utc": None,
    }

    if data_mode == "Historical Replay":
        try:
            options = cached_replay_options()
            presets = options.get("presets", [])
            preset_labels = {
                item["key"]: item["label"] for item in presets
            }
            preset_keys = [*preset_labels.keys(), "__custom__"]
            selected_key = st.sidebar.selectbox(
                "Scenario or date",
                options=preset_keys,
                index=0,
                format_func=lambda key: (
                    "Custom Date & Hour (UTC)"
                    if key == "__custom__"
                    else preset_labels.get(key, key)
                ),
                key="replay_preset_key",
            )

            if selected_key == "__custom__":
                min_dt = pd.Timestamp(options["min_reference_time_utc"]).date()
                max_dt = pd.Timestamp(options["max_reference_time_utc"]).date()
                chosen_date = st.sidebar.date_input(
                    "Archive date (UTC)",
                    value=max_dt,
                    min_value=min_dt,
                    max_value=max_dt,
                    key="replay_custom_date",
                )
                chosen_hour = st.sidebar.slider(
                    "Reference hour (UTC)",
                    min_value=0,
                    max_value=23,
                    value=12,
                    key="replay_custom_hour",
                )
                chosen_dt = datetime.combine(
                    chosen_date, dt_time(hour=int(chosen_hour)), tzinfo=UTC
                )
                replay_selection["reference_time_utc"] = chosen_dt.isoformat()
            else:
                replay_selection["preset"] = selected_key
                chosen_preset = next(
                    (p for p in presets if p["key"] == selected_key), None
                )
                if chosen_preset:
                    st.sidebar.caption(chosen_preset["description"])
        except DashboardAPIError:
            st.sidebar.caption("Historical archive options unavailable.")

    range_hours = st.sidebar.selectbox(
        "Forecast range",
        options=FORECAST_RANGES,
        index=3,
        format_func=lambda value: f"Next {value} hours",
    )

    timezone_label = st.sidebar.selectbox(
        "Display timezone",
        options=list(SUPPORTED_TIMEZONES.keys()),
        index=0,
    )

    with st.sidebar.expander(
        "Advanced filters",
        expanded=False,
    ):
        categories = st.multiselect(
            "AQI categories",
            options=AQI_CATEGORIES,
            default=[],
            placeholder="All categories",
            key="forecast_categories",
        )

        alert_levels = st.multiselect(
            "Alert levels",
            options=ALERT_LEVELS,
            default=[],
            placeholder="All levels",
            key="forecast_alert_levels",
        )

        alerts_only = st.toggle(
            "Show alert hours only",
            value=False,
            key="forecast_alerts_only",
        )

    st.sidebar.divider()

    if data_mode == "Live Forecast":
        refresh_clicked = st.sidebar.button(
            "↻  Run live forecast",
            help="Trigger live inference (OpenAQ / Open-Meteo fallback) and reload.",
            key="forecast_refresh",
            width="stretch",
        )

        if refresh_clicked:
            try:
                with st.spinner("Running live 72-hour inference..."):
                    FastAPIClient().refresh_forecast()
                clear_dashboard_api_cache()
                st.session_state["last_manual_refresh_utc"] = utc_now()
                st.rerun()
            except DashboardAPIError as exc:
                st.sidebar.warning(f"Live refresh fallback active: {exc}")
                clear_dashboard_api_cache()
                st.rerun()
    else:
        refresh_clicked = st.sidebar.button(
            "↻  Re-run replay",
            help="Recompute the selected historical 72-hour window.",
            key="replay_refresh",
            width="stretch",
        )
        if refresh_clicked:
            st.rerun()

    last_refresh = st.session_state.get("last_manual_refresh_utc")

    if isinstance(last_refresh, datetime):
        st.sidebar.caption(
            "Updated "
            + format_timestamp(
                last_refresh,
                timezone_name=(SUPPORTED_TIMEZONES[timezone_label]),
            )
        )
    else:
        st.sidebar.caption(
            "Live mode refreshes automatically via OpenAQ & Open-Meteo."
            if data_mode == "Live Forecast"
            else "Replay runs the exact XGBoost model on 2025–2026 archive data."
        )

    return {
        "data_mode": data_mode,
        "replay_selection": replay_selection,
        "range_hours": int(range_hours),
        "timezone_name": (SUPPORTED_TIMEZONES[timezone_label]),
        "categories": list(categories),
        "alert_levels": list(alert_levels),
        "alerts_only": bool(alerts_only),
    }


def _render_section_heading(
    *,
    kicker: str,
    title: str,
    description: str,
) -> None:
    """Render a consistent section heading."""

    st.markdown(
        f"""
        <div class="section-kicker">
            {kicker}
        </div>

        <div class="section-title">
            {title}
        </div>

        <div class="section-description">
            {description}
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_selected_hour(
    *,
    forecast_df: pd.DataFrame,
    timezone_name: str,
) -> None:
    """Render details for one selected forecast hour."""

    _render_section_heading(
        kicker="Forecast detail",
        title="Inspect a forecast hour",
        description=(
            "Explore the air-quality estimate and "
            "health interpretation for a specific hour."
        ),
    )

    horizon_options = forecast_df["forecast_horizon_hours"].astype(int).tolist()

    selected_horizon = st.selectbox(
        "Forecast hour",
        options=horizon_options,
        format_func=lambda horizon: f"Hour {horizon}",
    )

    selected_row = forecast_df.loc[
        forecast_df["forecast_horizon_hours"].eq(selected_horizon)
    ].iloc[0]

    detail_columns = st.columns(4)

    with detail_columns[0]:
        st.metric(
            "Target time",
            format_timestamp(
                selected_row["target_time_utc"],
                timezone_name=timezone_name,
            ),
        )

    with detail_columns[1]:
        st.metric(
            "PM2.5",
            format_pm25(selected_row["predicted_pm25_ug_m3"]),
        )

    with detail_columns[2]:
        st.metric(
            "Indicative AQI",
            format_aqi(selected_row["indicative_hourly_pm25_aqi"]),
        )

    with detail_columns[3]:
        st.metric(
            "Rolling AQI",
            format_aqi(selected_row["rolling_24h_pm25_aqi"]),
        )

    st.markdown("")

    interpretation_column, guidance_column = st.columns(
        [1, 1.35],
        gap="large",
    )

    with interpretation_column:
        st.markdown("#### AQI interpretation")

        st.write(
            "Indicative category  \n"
            f"**{selected_row['indicative_hourly_aqi_category']}**"
        )

        st.write(
            "Rolling category  \n"
            f"**{selected_row['rolling_24h_aqi_category'] or 'Not available'}**"
        )

        st.write(f"Alert level  \n**{selected_row['alert_level']}**")

        st.caption(f"Alert basis · {selected_row['alert_basis']}")

    with guidance_column:
        st.markdown("#### Health guidance")

        st.write(selected_row["health_message"])

        st.info(selected_row["recommended_action"])

        st.caption(
            "Official local guidance and professional medical advice take priority."
        )


def _render_hourly_table(
    *,
    forecast_df: pd.DataFrame,
    timezone_name: str,
) -> None:
    """Render a clean hourly forecast table."""

    _render_section_heading(
        kicker="Raw forecast view",
        title="Hourly forecast data",
        description=("Detailed hourly values behind the visual forecast."),
    )

    table_df = forecast_df.copy()

    table_df["Forecast time"] = table_df["target_time_utc"].apply(
        lambda value: format_timestamp(
            value,
            timezone_name=timezone_name,
            include_timezone=True,
        )
    )

    table_df["PM2.5"] = table_df["predicted_pm25_ug_m3"].apply(format_pm25)

    table_df["Indicative AQI"] = table_df["indicative_hourly_pm25_aqi"].apply(
        format_aqi
    )

    table_df["Rolling AQI"] = table_df["rolling_24h_pm25_aqi"].apply(format_aqi)

    table_df["Alert active"] = table_df["alert_is_active"].apply(format_boolean_status)

    display_columns = {
        "forecast_horizon_hours": "Horizon",
        "Forecast time": "Forecast time",
        "PM2.5": "PM2.5",
        "Indicative AQI": "Indicative AQI",
        "indicative_hourly_aqi_category": ("Indicative category"),
        "Rolling AQI": "Rolling AQI",
        "rolling_24h_aqi_category": ("Rolling category"),
        "alert_level": "Alert level",
        "Alert active": "Alert active",
        "health_message": "Health guidance",
    }

    final_table_df = table_df[list(display_columns.keys())].rename(
        columns=display_columns
    )

    st.dataframe(
        final_table_df,
        width="stretch",
        hide_index=True,
        height=500,
    )


def _render_methodology(
    *,
    forecast_payload: dict[str, Any],
) -> None:
    """Render concise forecast methodology notes."""

    with st.expander(
        "Location and forecast methodology",
        expanded=False,
    ):
        location = forecast_payload.get(
            "location",
            {},
        )

        st.write(f"**Reference location:** {location.get('name', 'Zafar Memon DHA')}")

        st.write(
            f"**Coordinates:** "
            f"{location.get('latitude', 24.814741)}, "
            f"{location.get('longitude', 67.067062)}"
        )

        st.write(
            "**Coverage:** One reference monitoring "
            "location rather than all of Karachi."
        )

        st.write("**Forecast horizon:** 72 hourly PM2.5 predictions.")

        st.write(
            "**AQI interpretation:** "
            "Indicative PM2.5-based AQI values "
            "derived from forecast concentrations."
        )


def _render_replay_banner(
    *,
    reference_time_utc: str,
    evaluation: dict[str, Any],
    timezone_name: str,
) -> None:
    """Render an evaluation banner when viewing historical replay."""

    formatted_ref = format_timestamp(
        reference_time_utc,
        timezone_name=timezone_name,
        include_timezone=True,
    )
    mae = evaluation.get("mae")
    rmse = evaluation.get("rmse")
    actual_max = evaluation.get("actual_max_pm25")

    pills_html = ""
    if evaluation.get("available"):
        pills_html = (
            f'<div class="eval-pills">'
            f'<div class="eval-chip">MAE <strong>{mae:.2f}</strong> µg/m³</div>'
            f'<div class="eval-chip">RMSE <strong>{rmse:.2f}</strong> µg/m³</div>'
            f'<div class="eval-chip">Observed Peak <strong>{actual_max:.1f}</strong> µg/m³</div>'
            f"</div>"
        )

    st.html(
        f"""
        <div class="replay-banner">
            <div>
                <div class="replay-banner-title">
                    Historical Replay Mode · Anchored {escape(formatted_ref)}
                </div>
                <div class="replay-banner-sub">
                    Running live XGBoost + persistence inference on recorded 2025–2026 Karachi archive data with actual observed overlay.
                </div>
            </div>
            {pills_html}
        </div>
        """
    )


def _prepare_actual_overlay(
    actual_observations: list[dict[str, Any]],
    *,
    timezone_name: str,
    maximum_horizon_time: pd.Timestamp | None,
) -> pd.DataFrame | None:
    """Convert replay actuals into a timezone-aligned DataFrame for plotting."""

    if not actual_observations:
        return None
    actual_df = pd.DataFrame(actual_observations)
    actual_df["target_time_utc"] = pd.to_datetime(
        actual_df["target_time_utc"], utc=True, errors="coerce"
    )
    actual_df = actual_df.dropna(subset=["target_time_utc"]).sort_values(
        "target_time_utc"
    )
    if maximum_horizon_time is not None:
        actual_df = actual_df.loc[
            actual_df["target_time_utc"].le(maximum_horizon_time)
        ]
    actual_df["display_time"] = actual_df["target_time_utc"].dt.tz_convert(
        timezone_name
    )
    return actual_df


def render_forecast_page() -> None:
    """Render the complete Forecast dashboard page."""

    apply_dashboard_theme()

    settings = get_dashboard_settings()

    controls = _render_sidebar()

    is_replay = controls["data_mode"] == "Historical Replay"
    replay_payload: dict[str, Any] | None = None
    actual_df: pd.DataFrame | None = None

    try:
        if is_replay:
            with st.spinner("Running historical replay inference..."):
                replay_sel = controls["replay_selection"]
                replay_payload = FastAPIClient().run_replay(
                    reference_time_utc=replay_sel.get("reference_time_utc"),
                    preset=replay_sel.get("preset"),
                )
                forecast_payload = replay_payload["forecast"]
                readiness_payload = {
                    "status": "READY_WITH_LIMITATIONS",
                    "freshness": forecast_payload.get("freshness", {}),
                    "source_degraded": False,
                }
                full_forecast_df = prepare_hourly_forecast(forecast_payload)
        else:
            with st.spinner("Loading the latest forecast..."):
                readiness_payload = cached_readiness()
                freshness_status = str(
                    (readiness_payload.get("freshness") or {}).get("status", "")
                ).upper()
                if (
                    freshness_status == "STALE"
                    and not st.session_state.get("auto_refreshed_on_boot")
                ):
                    st.session_state["auto_refreshed_on_boot"] = True
                    try:
                        FastAPIClient().refresh_forecast()
                        clear_dashboard_api_cache()
                        readiness_payload = cached_readiness()
                    except DashboardAPIError:
                        pass
                forecast_payload = cached_forecast()
                full_forecast_df = prepare_hourly_forecast(forecast_payload)

    except (
        DashboardAPIError,
        DashboardDataError,
    ) as error:
        render_api_error(error)
        return

    prepared_df = add_display_timezone(
        full_forecast_df,
        timezone_name=(controls["timezone_name"]),
    )

    filtered_df = filter_hourly_forecast(
        prepared_df,
        maximum_horizon=(controls["range_hours"]),
        categories=(controls["categories"]),
        alert_levels=(controls["alert_levels"]),
        alerts_only=(controls["alerts_only"]),
    )

    if is_replay and replay_payload is not None and not filtered_df.empty:
        actual_df = _prepare_actual_overlay(
            replay_payload.get("actual_observations", []),
            timezone_name=controls["timezone_name"],
            maximum_horizon_time=filtered_df["target_time_utc"].max(),
        )

    render_dashboard_header(
        title=settings.dashboard_title,
        forecast_payload=(forecast_payload),
        readiness_payload=(readiness_payload),
        forecast_df=prepared_df,
        timezone_name=(controls["timezone_name"]),
    )

    if is_replay and replay_payload is not None:
        _render_replay_banner(
            reference_time_utc=str(replay_payload.get("reference_time_utc", "")),
            evaluation=replay_payload.get("evaluation", {}),
            timezone_name=controls["timezone_name"],
        )
    else:
        render_forecast_status_notice(readiness_payload)

    if filtered_df.empty:
        render_empty_forecast()
        return

    render_metric_cards(
        summary=forecast_payload.get(
            "summary",
            {},
        ),
        forecast_df=filtered_df,
        timezone_name=(controls["timezone_name"]),
    )

    st.markdown("")

    overview_tab, analysis_tab, data_tab = st.tabs(
        [
            "Overview",
            "AQI analysis",
            "Hourly data",
        ]
    )

    with overview_tab:
        st.markdown("")

        _render_section_heading(
            kicker="Forecast trajectory",
            title="PM2.5 outlook",
            description=(
                "Expected PM2.5 concentration across the selected forecast horizon."
            ),
        )

        st.plotly_chart(
            build_pm25_chart(filtered_df, actual_df=actual_df),
            width="stretch",
            config=PLOT_CONFIG,
        )

        st.markdown("")

        _render_section_heading(
            kicker="Air-quality outlook",
            title="AQI category timeline",
            description=(
                "A compact view of how expected air-quality conditions change by hour."
            ),
        )

        st.plotly_chart(
            build_category_timeline(filtered_df),
            width="stretch",
            config=PLOT_CONFIG,
        )

        st.markdown("")

        _render_methodology(
            forecast_payload=(forecast_payload),
        )

    with analysis_tab:
        st.markdown("")

        _render_section_heading(
            kicker="Indicative AQI",
            title="Hourly AQI outlook",
            description=(
                "Indicative hourly AQI derived from each PM2.5 forecast value."
            ),
        )

        st.plotly_chart(
            build_indicative_aqi_chart(filtered_df),
            width="stretch",
            config=PLOT_CONFIG,
        )

        st.caption(
            "Indicative AQI shows the expected "
            "air-quality category for each hourly "
            "PM2.5 prediction."
        )

        st.markdown("")

        rolling_figure = build_rolling_aqi_chart(filtered_df)

        _render_section_heading(
            kicker="Rolling exposure",
            title="Rolling 24-hour AQI",
            description=(
                "Trailing 24-hour PM2.5 exposure using observed and forecast values."
            ),
        )

        if rolling_figure is None:
            render_no_rolling_aqi()
        else:
            st.plotly_chart(
                rolling_figure,
                width="stretch",
                config=PLOT_CONFIG,
            )

            st.caption("Rolling AQI summarizes the trailing 24-hour PM2.5 window.")

    with data_tab:
        st.markdown("")

        _render_selected_hour(
            forecast_df=filtered_df,
            timezone_name=(controls["timezone_name"]),
        )

        st.divider()

        _render_hourly_table(
            forecast_df=filtered_df,
            timezone_name=(controls["timezone_name"]),
        )
