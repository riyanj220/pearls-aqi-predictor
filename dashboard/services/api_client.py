"""Reusable FastAPI client for the Streamlit dashboard."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from dashboard.config import (
    DashboardSettings,
    get_dashboard_settings,
)


class DashboardAPIError(RuntimeError):
    """Base exception for dashboard API failures."""


class DashboardAPIConnectionError(DashboardAPIError):
    """Raised when FastAPI cannot be reached."""


class DashboardAPITimeoutError(DashboardAPIError):
    """Raised when a FastAPI request times out."""


class DashboardAPIResponseError(DashboardAPIError):
    """Raised for a structured non-success API response."""

    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)

        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}
        self.request_id = request_id


class DashboardAPIContractError(DashboardAPIError):
    """Raised when an API response violates the expected shape."""


@dataclass(frozen=True)
class APIResult:
    """One successful API response."""

    payload: dict[str, Any]
    request_id: str | None


class _InProcessResponse:
    """Minimal response wrapper matching requests.Response for in-process calls."""

    def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.headers: dict[str, str] = {"X-Request-ID": "inprocess"}

    def json(self) -> dict[str, Any]:
        return self._payload


class _InProcessAPIClient:
    """Synchronous in-process adapter calling FastAPI services directly (no event loop)."""

    def __init__(self) -> None:
        import os

        os.environ.setdefault("ARTIFACT_BACKEND", "local")
        os.environ.setdefault("FEATURE_STORE_BACKEND", "local")
        os.environ.setdefault("MODEL_REGISTRY_BACKEND", "local")
        os.environ.setdefault("MODEL_LOADING_MODE", "LOCAL_ARTIFACT")
        os.environ.setdefault("PEARLS_API_ARTIFACT_BACKEND", "local")

        from app.api.config import get_api_settings
        from app.api.services.artifact_repository import ArtifactRepository

        get_api_settings.cache_clear()
        self._settings = get_api_settings()
        self._repository = ArtifactRepository(self._settings)

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> _InProcessResponse:
        from app.api.errors import APIServiceError
        from app.api.routes.forecast import (
            get_replay_options,
            refresh_live_forecast,
            run_replay_forecast,
        )
        from app.api.routes.health import get_liveness
        from app.api.schemas.forecast import ReplayRequest
        from app.api.services.alert_service import AlertService
        from app.api.services.forecast_service import ForecastService
        from app.api.services.metadata_service import MetadataService
        from app.api.services.readiness_service import ReadinessService

        normalized = "/" + path.lstrip("/")
        if normalized.startswith("/api/v1/"):
            normalized = normalized[len("/api/v1") :]

        try:
            if method == "GET" and normalized == "/health/live":
                return _InProcessResponse(
                    get_liveness(self._settings).model_dump(mode="json")
                )
            if method == "GET" and normalized == "/health/ready":
                readiness = ReadinessService(
                    settings=self._settings, repository=self._repository
                ).evaluate()
                status = (
                    503
                    if readiness.status
                    in {"NOT_READY", "STALE_FORECAST", "INVALID_ARTIFACTS"}
                    else 200
                )
                return _InProcessResponse(readiness.model_dump(mode="json"), status_code=status)
            if method == "GET" and normalized == "/forecast":
                bundle = self._repository.load_latest()
                return _InProcessResponse(
                    ForecastService(settings=self._settings)
                    .build_complete_forecast(bundle)
                    .model_dump(mode="json")
                )
            if method == "GET" and normalized == "/forecast/summary":
                bundle = self._repository.load_latest()
                return _InProcessResponse(
                    ForecastService(settings=self._settings)
                    .build_summary(bundle)
                    .model_dump(mode="json")
                )
            if method == "GET" and normalized == "/forecast/replay/options":
                return _InProcessResponse(get_replay_options().model_dump(mode="json"))
            if method == "POST" and normalized == "/forecast/replay":
                req = ReplayRequest(**(json or {}))
                return _InProcessResponse(
                    run_replay_forecast(request=req, settings=self._settings).model_dump(
                        mode="json"
                    )
                )
            if method == "POST" and normalized == "/forecast/refresh":
                return _InProcessResponse(
                    refresh_live_forecast(
                        settings=self._settings, repository=self._repository
                    ).model_dump(mode="json")
                )
            if method == "GET" and normalized == "/alerts":
                bundle = self._repository.load_latest()
                return _InProcessResponse(
                    AlertService(settings=self._settings)
                    .build_collection(bundle=bundle)
                    .model_dump(mode="json")
                )
            if method == "GET" and normalized == "/alerts/active":
                bundle = self._repository.load_latest()
                include_upcoming = bool((params or {}).get("include_upcoming", True))
                return _InProcessResponse(
                    AlertService(settings=self._settings)
                    .build_active_collection(
                        bundle=bundle, include_upcoming=include_upcoming
                    )
                    .model_dump(mode="json")
                )
            if method == "GET" and normalized == "/metadata":
                bundle = self._repository.load_latest()
                return _InProcessResponse(
                    MetadataService(settings=self._settings)
                    .build_metadata(bundle)
                    .model_dump(mode="json")
                )
            if method == "GET" and normalized == "/pipeline/status":
                bundle = self._repository.load_latest()
                return _InProcessResponse(
                    MetadataService(settings=self._settings)
                    .build_pipeline_status(bundle)
                    .model_dump(mode="json")
                )
        except APIServiceError as exc:
            return _InProcessResponse(
                {
                    "error": {
                        "code": exc.code,
                        "message": exc.message,
                        "details": exc.details,
                    }
                },
                status_code=exc.status_code,
            )

        return _InProcessResponse(
            {"error": {"code": "NOT_FOUND", "message": f"Unknown route: {normalized}"}},
            status_code=404,
        )


@lru_cache(maxsize=1)
def _get_inprocess_test_client() -> _InProcessAPIClient:
    """Lazily create a synchronous in-process API adapter for standalone deployments."""

    return _InProcessAPIClient()


class FastAPIClient:
    """Central HTTP client for all dashboard API calls."""

    _use_inprocess_fallback: bool = False

    def __init__(
        self,
        settings: DashboardSettings | None = None,
    ) -> None:
        self.settings = settings or get_dashboard_settings()

        self._session = requests.Session()

        retry_strategy = Retry(
            total=2,
            connect=2,
            read=1,
            backoff_factor=0.3,
            status_forcelist=(
                502,
                503,
                504,
            ),
            allowed_methods=frozenset({"GET"}),
            raise_on_status=False,
        )

        adapter = HTTPAdapter(max_retries=retry_strategy)

        self._session.mount(
            "http://",
            adapter,
        )

        self._session.mount(
            "https://",
            adapter,
        )

    def _url(self, path: str) -> str:
        """Build a complete API URL."""

        normalized_path = "/" + path.lstrip("/")

        return f"{self.settings.fastapi_base_url}{normalized_path}"

    def _can_use_inprocess_fallback(self) -> bool:
        """Allow in-process FastAPI fallback only for default localhost URLs."""

        parsed = urlparse(self.settings.fastapi_base_url)
        return parsed.hostname in {"localhost", "127.0.0.1"}

    def _call_transport(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout_seconds: float,
    ) -> Any:
        """Execute request over HTTP, falling back to in-process TestClient if local API is absent."""

        url = self._url(path)

        if FastAPIClient._use_inprocess_fallback and self._can_use_inprocess_fallback():
            inprocess = _get_inprocess_test_client()
            inprocess_path = f"/api/v1/{path.lstrip('/')}"
            return inprocess.request(method, inprocess_path, params=params, json=json_body)

        try:
            if method == "GET":
                return self._session.get(
                    url,
                    params=params,
                    timeout=timeout_seconds,
                    headers={"Accept": "application/json"},
                )
            if method == "POST":
                return self._session.post(
                    url,
                    json=json_body,
                    timeout=timeout_seconds,
                    headers={"Accept": "application/json"},
                )
            return self._session.request(
                method=method,
                url=url,
                params=params,
                json=json_body,
                timeout=timeout_seconds,
                headers={"Accept": "application/json"},
            )
        except requests.Timeout as exc:
            raise DashboardAPITimeoutError(f"FastAPI request timed out: {url}") from exc
        except requests.ConnectionError as exc:
            if self._can_use_inprocess_fallback():
                FastAPIClient._use_inprocess_fallback = True
                inprocess = _get_inprocess_test_client()
                inprocess_path = f"/api/v1/{path.lstrip('/')}"
                return inprocess.request(
                    method, inprocess_path, params=params, json=json_body
                )
            raise DashboardAPIConnectionError(
                f"Could not connect to FastAPI: {url}"
            ) from exc
        except requests.RequestException as exc:
            raise DashboardAPIConnectionError(f"FastAPI request failed: {url}") from exc

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout_seconds: float | None = None,
        allow_stale_readiness: bool = False,
    ) -> APIResult:
        """Execute one safe HTTP request against FastAPI."""

        effective_timeout = (
            timeout_seconds
            if timeout_seconds is not None
            else self.settings.dashboard_request_timeout_seconds
        )

        response = self._call_transport(
            method,
            path,
            params=params,
            json_body=json_body,
            timeout_seconds=effective_timeout,
        )

        try:
            payload = response.json()
        except (requests.JSONDecodeError, ValueError) as exc:
            raise DashboardAPIContractError("FastAPI returned invalid JSON.") from exc

        if not isinstance(payload, dict):
            raise DashboardAPIContractError("FastAPI response must be a JSON object.")

        request_id = response.headers.get("X-Request-ID")

        if (
            allow_stale_readiness
            and response.status_code == 503
            and payload.get("forecast_available") is True
        ):
            return APIResult(payload=payload, request_id=request_id)

        if not (200 <= response.status_code < 400):
            error = payload.get("error", {})

            if isinstance(error, dict):
                code = str(error.get("code", "API_REQUEST_FAILED"))
                message = str(error.get("message", "The API request failed."))
                details = error.get("details", {})
                if not isinstance(details, dict):
                    details = {}
                request_id = error.get("request_id") or request_id
            else:
                code = "API_REQUEST_FAILED"
                message = "The API request failed."
                details = {}

            raise DashboardAPIResponseError(
                status_code=response.status_code,
                code=code,
                message=message,
                details=details,
                request_id=str(request_id) if request_id else None,
            )

        return APIResult(payload=payload, request_id=request_id)

    def _get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> APIResult:
        """Execute one safe GET request."""

        return self._request("GET", path, params=params)

    def _post(
        self,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout_seconds: float | None = None,
    ) -> APIResult:
        """Execute one safe POST request."""

        return self._request(
            "POST",
            path,
            json_body=json_body,
            timeout_seconds=timeout_seconds,
        )

    def get_liveness(self) -> dict[str, Any]:
        return self._get("/health/live").payload

    def get_readiness(self) -> dict[str, Any]:
        return self._request("GET", "/health/ready", allow_stale_readiness=True).payload

    def get_forecast(self) -> dict[str, Any]:
        return self._get("/forecast").payload

    def get_hourly_forecast(
        self,
        *,
        minimum_horizon: int | None = None,
        maximum_horizon: int | None = None,
        category: str | None = None,
        alert_level: str | None = None,
        alerts_only: bool = False,
    ) -> dict[str, Any]:
        params = {
            "minimum_horizon": minimum_horizon,
            "maximum_horizon": maximum_horizon,
            "category": category,
            "alert_level": alert_level,
            "alerts_only": alerts_only,
        }

        clean_params = {
            key: value for key, value in params.items() if value is not None
        }

        return self._get(
            "/forecast/hourly",
            params=clean_params,
        ).payload

    def get_summary(self) -> dict[str, Any]:
        return self._get("/forecast/summary").payload

    def get_alerts(
        self,
        *,
        minimum_level: str | None = None,
        hazardous_only: bool = False,
    ) -> dict[str, Any]:
        params = {
            "minimum_level": minimum_level,
            "hazardous_only": hazardous_only,
        }

        clean_params = {
            key: value for key, value in params.items() if value is not None
        }

        return self._get(
            "/alerts",
            params=clean_params,
        ).payload

    def get_active_alerts(
        self,
        *,
        include_upcoming: bool = True,
    ) -> dict[str, Any]:
        return self._get(
            "/alerts/active",
            params={"include_upcoming": (include_upcoming)},
        ).payload

    def get_metadata(self) -> dict[str, Any]:
        return self._get("/metadata").payload

    def get_pipeline_status(
        self,
    ) -> dict[str, Any]:
        return self._get("/pipeline/status").payload

    def refresh_forecast(self) -> dict[str, Any]:
        return self._post("/forecast/refresh", timeout_seconds=45.0).payload

    def get_replay_options(self) -> dict[str, Any]:
        return self._get("/forecast/replay/options").payload

    def run_replay(
        self,
        *,
        reference_time_utc: str | None = None,
        preset: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if reference_time_utc is not None:
            body["reference_time_utc"] = reference_time_utc
        if preset is not None:
            body["preset"] = preset
        return self._post(
            "/forecast/replay",
            json_body=body,
            timeout_seconds=30.0,
        ).payload


def clear_dashboard_api_cache() -> None:
    """Clear all Streamlit API response caches."""

    try:
        import streamlit as st
    except ImportError:
        return

    st.cache_data.clear()


def get_cached_api_client() -> FastAPIClient:
    """Return a lightweight API client."""

    return FastAPIClient()


def cached_forecast() -> dict[str, Any]:
    """Load the complete forecast with a short Streamlit TTL."""

    import streamlit as st

    settings = get_dashboard_settings()

    @st.cache_data(
        ttl=settings.dashboard_cache_ttl_seconds,
        show_spinner=False,
    )
    def _load(
        base_url: str,
    ) -> dict[str, Any]:
        client = FastAPIClient(settings)
        return client.get_forecast()

    return _load(settings.fastapi_base_url)


def cached_replay_options() -> dict[str, Any]:
    """Load historical replay bounds and curated presets."""

    import streamlit as st

    settings = get_dashboard_settings()

    @st.cache_data(
        ttl=max(settings.dashboard_cache_ttl_seconds, 300),
        show_spinner=False,
    )
    def _load(base_url: str) -> dict[str, Any]:
        client = FastAPIClient(settings)
        return client.get_replay_options()

    return _load(settings.fastapi_base_url)


def cached_readiness() -> dict[str, Any]:
    """Load readiness with a short Streamlit TTL."""

    import streamlit as st

    settings = get_dashboard_settings()

    @st.cache_data(
        ttl=settings.dashboard_cache_ttl_seconds,
        show_spinner=False,
    )
    def _load(
        base_url: str,
    ) -> dict[str, Any]:
        client = FastAPIClient(settings)

        return client.get_readiness()

    return _load(settings.fastapi_base_url)


def cached_replay_options() -> dict[str, Any]:
    """Load historical replay bounds and curated presets."""

    import streamlit as st

    settings = get_dashboard_settings()

    @st.cache_data(
        ttl=max(settings.dashboard_cache_ttl_seconds, 300),
        show_spinner=False,
    )
    def _load(base_url: str) -> dict[str, Any]:
        client = FastAPIClient(settings)
        return client.get_replay_options()

    return _load(settings.fastapi_base_url)


def cached_alerts() -> dict[str, Any]:
    """Load all alert episodes with a short Streamlit cache."""

    import streamlit as st

    settings = get_dashboard_settings()

    @st.cache_data(
        ttl=settings.dashboard_cache_ttl_seconds,
        show_spinner=False,
    )
    def _load(
        base_url: str,
    ) -> dict[str, Any]:
        client = FastAPIClient(settings)

        return client.get_alerts()

    return _load(settings.fastapi_base_url)


def cached_replay_options() -> dict[str, Any]:
    """Load historical replay bounds and curated presets."""

    import streamlit as st

    settings = get_dashboard_settings()

    @st.cache_data(
        ttl=max(settings.dashboard_cache_ttl_seconds, 300),
        show_spinner=False,
    )
    def _load(base_url: str) -> dict[str, Any]:
        client = FastAPIClient(settings)
        return client.get_replay_options()

    return _load(settings.fastapi_base_url)


def cached_active_alerts() -> dict[str, Any]:
    """Load current and upcoming alert episodes."""

    import streamlit as st

    settings = get_dashboard_settings()

    @st.cache_data(
        ttl=settings.dashboard_cache_ttl_seconds,
        show_spinner=False,
    )
    def _load(
        base_url: str,
    ) -> dict[str, Any]:
        client = FastAPIClient(settings)

        return client.get_active_alerts(include_upcoming=True)

    return _load(settings.fastapi_base_url)


def cached_replay_options() -> dict[str, Any]:
    """Load historical replay bounds and curated presets."""

    import streamlit as st

    settings = get_dashboard_settings()

    @st.cache_data(
        ttl=max(settings.dashboard_cache_ttl_seconds, 300),
        show_spinner=False,
    )
    def _load(base_url: str) -> dict[str, Any]:
        client = FastAPIClient(settings)
        return client.get_replay_options()

    return _load(settings.fastapi_base_url)


def cached_metadata() -> dict[str, Any]:
    """Load public metadata."""

    import streamlit as st

    settings = get_dashboard_settings()

    @st.cache_data(
        ttl=settings.dashboard_cache_ttl_seconds,
        show_spinner=False,
    )
    def _load(
        base_url: str,
    ) -> dict[str, Any]:
        client = FastAPIClient(settings)

        return client.get_metadata()

    return _load(settings.fastapi_base_url)


def cached_replay_options() -> dict[str, Any]:
    """Load historical replay bounds and curated presets."""

    import streamlit as st

    settings = get_dashboard_settings()

    @st.cache_data(
        ttl=max(settings.dashboard_cache_ttl_seconds, 300),
        show_spinner=False,
    )
    def _load(base_url: str) -> dict[str, Any]:
        client = FastAPIClient(settings)
        return client.get_replay_options()

    return _load(settings.fastapi_base_url)


def cached_pipeline_status() -> dict[str, Any]:
    """Load the latest pipeline status."""

    import streamlit as st

    settings = get_dashboard_settings()

    @st.cache_data(
        ttl=settings.dashboard_cache_ttl_seconds,
        show_spinner=False,
    )
    def _load(
        base_url: str,
    ) -> dict[str, Any]:
        client = FastAPIClient(settings)

        return client.get_pipeline_status()

    return _load(settings.fastapi_base_url)


def cached_replay_options() -> dict[str, Any]:
    """Load historical replay bounds and curated presets."""

    import streamlit as st

    settings = get_dashboard_settings()

    @st.cache_data(
        ttl=max(settings.dashboard_cache_ttl_seconds, 300),
        show_spinner=False,
    )
    def _load(base_url: str) -> dict[str, Any]:
        client = FastAPIClient(settings)
        return client.get_replay_options()

    return _load(settings.fastapi_base_url)


def cached_liveness() -> dict[str, Any]:
    """Load FastAPI process liveness."""

    import streamlit as st

    settings = get_dashboard_settings()

    @st.cache_data(
        ttl=settings.dashboard_cache_ttl_seconds,
        show_spinner=False,
    )
    def _load(
        base_url: str,
    ) -> dict[str, Any]:
        client = FastAPIClient(settings)

        return client.get_liveness()

    return _load(settings.fastapi_base_url)


def cached_replay_options() -> dict[str, Any]:
    """Load historical replay bounds and curated presets."""

    import streamlit as st

    settings = get_dashboard_settings()

    @st.cache_data(
        ttl=max(settings.dashboard_cache_ttl_seconds, 300),
        show_spinner=False,
    )
    def _load(base_url: str) -> dict[str, Any]:
        client = FastAPIClient(settings)
        return client.get_replay_options()

    return _load(settings.fastapi_base_url)
