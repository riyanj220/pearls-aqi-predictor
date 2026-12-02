"""API integration tests for replay options, replay execution, and refresh."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.api.config import get_api_settings
from app.api.main import create_application
from app.core.config import PROJECT_ROOT

TEST_ARTIFACT_DIRECTORY = PROJECT_ROOT / "tests" / "fixtures" / "aqi" / "latest"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Create a FastAPI test client using deterministic fixture artifacts."""

    monkeypatch.setenv(
        "PEARLS_API_PHASE_6_LATEST_DIRECTORY",
        str(TEST_ARTIFACT_DIRECTORY),
    )
    monkeypatch.setenv("PEARLS_API_ARTIFACT_CACHE_SECONDS", "0")
    monkeypatch.setenv("PEARLS_API_FORECAST_AGING_THRESHOLD_HOURS", "999998")
    monkeypatch.setenv("PEARLS_API_FORECAST_STALENESS_THRESHOLD_HOURS", "999999")

    get_api_settings.cache_clear()
    application = create_application()
    with TestClient(application) as test_client:
        yield test_client
    get_api_settings.cache_clear()


def test_replay_options_and_preset_execution(client: TestClient) -> None:
    """Replay endpoints should list presets and run valid 72h historical forecasts."""

    options_resp = client.get("/api/v1/forecast/replay/options")
    assert options_resp.status_code == 200
    options_payload = options_resp.json()
    assert options_payload["total_valid_windows"] > 0
    assert len(options_payload["presets"]) == 4

    replay_resp = client.post(
        "/api/v1/forecast/replay",
        json={"preset": "clean_monsoon"},
    )
    assert replay_resp.status_code == 200
    replay_payload = replay_resp.json()
    assert replay_payload["source_mode"] == "HISTORICAL_REPLAY"
    assert len(replay_payload["forecast"]["hourly_forecast"]) == 72
    assert len(replay_payload["actual_observations"]) == 72
    assert replay_payload["evaluation"]["available"] is True
