"""Streamlit application entry point."""

from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

PROJECT_ROOT = Path(__file__).resolve().parents[1]

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


st.set_page_config(
    page_title="Pearls AQI Predictor",
    page_icon="🌍",
    layout="wide",
    initial_sidebar_state="expanded",
)


from dashboard.pages import (
    render_alerts_page,
    render_forecast_page,
    render_system_status_page,
)

forecast_page = st.Page(
    render_forecast_page,
    title="Forecast",
    icon=":material/air:",
    default=True,
)

alerts_page = st.Page(
    render_alerts_page,
    title="Alerts",
    icon=":material/notifications_active:",
)

system_status_page = st.Page(
    render_system_status_page,
    title="System Status",
    icon=":material/monitor_heart:",
)

navigation = st.navigation(
    {
        "Dashboard": [
            forecast_page,
            alerts_page,
        ],
        "Operations": [
            system_status_page,
        ],
    }
)

navigation.run()
