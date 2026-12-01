# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Authenticated dashboard observability metrics endpoints (/api/v1/metrics)."""

from collections.abc import Collection

from fastapi import APIRouter, Depends, Query

from devops_ai.api.auth import APIHTTPError, AuthenticatedUser, get_container, require_roles
from devops_ai.api.deps import APIContainer
from devops_ai.api.observability_service import (
    ALLOWED_SUMMARY_WINDOWS,
    ALLOWED_TIMESERIES_METRICS,
    ALLOWED_TIMESERIES_WINDOWS,
)
from devops_ai.api.schemas import MetricsSummaryResponse, MetricsTimeseriesResponse

router = APIRouter(prefix="/metrics", tags=["metrics"])


def _validate_allowlisted_param(value: str, allowed: Collection[str], label: str) -> None:
    """Validate a query parameter against an imported service allowlist."""
    if value not in allowed:
        raise APIHTTPError(
            status_code=422,
            code="VALIDATION_ERROR",
            message=f"Unsupported {label} '{value}'. Allowed: {sorted(allowed)}",
        )


@router.get("/summary", response_model=MetricsSummaryResponse)
def metrics_summary(
    window: str = Query(
        default="1h",
        description=f"Summary window label. Allowed: {', '.join(sorted(ALLOWED_SUMMARY_WINDOWS))}",
    ),
    _: AuthenticatedUser = Depends(require_roles("viewer", "operator", "admin")),
    container: APIContainer = Depends(get_container),
) -> MetricsSummaryResponse:
    """Return instant telemetry summary via Prometheus, MetricsServer, or local registry."""
    _validate_allowlisted_param(window, ALLOWED_SUMMARY_WINDOWS, "summary window")
    payload = container.metrics_reader.get_metrics_summary(window=window)
    return MetricsSummaryResponse.model_validate(payload)


@router.get("/timeseries", response_model=MetricsTimeseriesResponse)
def metrics_timeseries(
    metric: str = Query(
        ...,
        description=f"Allowlisted metric identifier. Allowed: {', '.join(sorted(ALLOWED_TIMESERIES_METRICS))}",
    ),
    window: str = Query(
        default="1h",
        description=f"Query range window. Allowed: {', '.join(sorted(ALLOWED_TIMESERIES_WINDOWS))}",
    ),
    _: AuthenticatedUser = Depends(require_roles("viewer", "operator", "admin")),
    container: APIContainer = Depends(get_container),
) -> MetricsTimeseriesResponse:
    """Return allowlisted Prometheus historical range series for the requested metric and window."""
    _validate_allowlisted_param(metric, ALLOWED_TIMESERIES_METRICS, "timeseries metric")
    _validate_allowlisted_param(window, ALLOWED_TIMESERIES_WINDOWS, "window")
    payload = container.prometheus_service.query_timeseries(metric=metric, window=window)
    return MetricsTimeseriesResponse.model_validate(payload)
