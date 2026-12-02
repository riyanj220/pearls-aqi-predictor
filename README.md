---
title: Pearls AQI Predictor
emoji: 🌍
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
---

# Pearls AQI Predictor

A **72-hour PM2.5 & U.S. EPA AQI forecasting system** for **Zafar Memon DHA, Karachi**, combining a hybrid Persistence (1–12h) + XGBoost (13–72h) model, automated alert episode detection, FastAPI serving, and an interactive Streamlit dashboard.

> **Full Documentation:** For the complete engineering architecture, EDA, feature engineering, MLOps lifecycle, and evaluation methodology, see [`pearls_aqi_predictor_internship_documentation.pdf`](./pearls_aqi_predictor_internship_documentation.pdf) (and [`AQI_PROJECT_INTERVIEW_WALKTHROUGH.md`](./AQI_PROJECT_INTERVIEW_WALKTHROUGH.md)).

---

## Dashboard Preview

### Live 72-Hour Forecast
![Live Forecast Dashboard](docs/images/dashboard_forecast.png)

### Historical Replay & Model Evaluation (2025–2026 Archive)
![Historical Replay Mode](docs/images/dashboard_replay.png)

<details>
<summary>More screenshots (Alerts &amp; System Status)</summary>

![Alerts Page](docs/images/dashboard_alerts.png)
![System Status Page](docs/images/dashboard_system_status.png)

</details>

---

## Key Features

- **Resilient 3-Tier Data Pipeline**: Fetches live PM2.5 from **OpenAQ v3** (with backup Karachi sensor fallback) and automatically falls back to **Open-Meteo Air Quality** + **Open-Meteo Weather** when physical sensors go offline.
- **Interactive Historical Replay**: Run the exact hybrid XGBoost model on any window across the 1-year canonical Karachi archive (`2025-07` to `2026-07`) with live **Predicted vs. Actual** overlay and MAE/RMSE metrics.
- **EPA AQI & Alert Engine**: Computes indicative hourly AQI, rolling 24-hour AQI, and grouped alert episodes (`NORMAL` → `EMERGENCY`).
- **Single-Container Deployment**: FastAPI (`:8000`) + Streamlit (`:7860`) + 6-hour background forecast refresh job packaged in one Docker container for **Hugging Face Spaces**, backed by a GitHub Actions scheduled inference workflow.

---

## Quick Start (Local)

```bash
# 1. Install dependencies
uv sync --locked --all-groups

# 2. (Optional) Generate a fresh live forecast locally
uv run python -m app.pipelines.publish_forecast

# 3. Start FastAPI and Streamlit
uv run uvicorn app.api.main:app --host 127.0.0.1 --port 8000 &
uv run streamlit run dashboard/app.py --server.port 8501
```

Run tests:

```bash
uv run pytest -q
```
