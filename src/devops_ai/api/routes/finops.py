# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Authenticated FinOps cost analysis, anomaly, forecasting, and optimization endpoints (/api/v1/finops)."""

import datetime
from typing import Callable, Optional, TypeVar

from fastapi import APIRouter, Depends, Query

from devops_ai.api.auth import (
    APIHTTPError,
    AuthenticatedUser,
    get_container,
    require_permissions,
    require_permissions_with_csrf,
)
from devops_ai.api.deps import APIContainer
from devops_ai.api.schemas import (
    ErrorResponse,
    FinOpsAnalyzeRequest,
    FinOpsAnomaliesResponse,
    FinOpsAnomalyRequest,
    FinOpsBillingImportRequest,
    FinOpsForecastResponse,
    FinOpsImportResponse,
    FinOpsRecommendationsResponse,
    FinOpsSummaryResponse,
)
from devops_ai.api.security import strip_host_paths
from devops_ai.core.exceptions import BillingDataError
from devops_ai.finops.models import (
    AnomalySeverity,
    CloudProvider,
    ForecastMethod,
    OptimizationRisk,
    ResourceCategory,
)

router = APIRouter(
    prefix="/finops",
    tags=["finops"],
    responses={
        401: {"model": ErrorResponse, "description": "Authentication required"},
        403: {"model": ErrorResponse, "description": "Insufficient permissions or CSRF rejection"},
        422: {"model": ErrorResponse, "description": "Validation or billing data error"},
    },
)

_T = TypeVar("_T")


def _run_finops(fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except BillingDataError as exc:
        msg = strip_host_paths(str(exc))
        if "not found or was evicted" in msg:
            raise APIHTTPError(
                status_code=404,
                code="DATASET_NOT_FOUND",
                message=msg,
            ) from None
        raise


@router.post(
    "/billing/import",
    response_model=FinOpsImportResponse,
    responses={
        413: {"model": ErrorResponse, "description": "Billing import payload exceeds size limit"},
    },
)
def import_finops_billing(
    payload: FinOpsBillingImportRequest,
    user: AuthenticatedUser = Depends(require_permissions_with_csrf("finops:analyze")),
    container: APIContainer = Depends(get_container),
) -> FinOpsImportResponse:
    """Import bounded CSV or JSON billing records into in-memory FinOps storage."""
    encoded_bytes = len(payload.content.encode("utf-8"))
    max_bytes = container.settings.finops_api_max_upload_bytes
    if encoded_bytes > max_bytes:
        raise APIHTTPError(
            status_code=413,
            code="PAYLOAD_TOO_LARGE",
            message=f"Billing payload ({encoded_bytes} bytes) exceeds maximum allowed ({max_bytes} bytes).",
        )

    info, summary = _run_finops(
        lambda: container.finops_service.import_billing(
            content=payload.content,
            file_format=payload.file_format,
            dataset_name=payload.dataset_name,
            actor_user_id=user.user_id,
        )
    )
    return FinOpsImportResponse(dataset=info, summary=summary)


@router.get(
    "/summary",
    response_model=FinOpsSummaryResponse,
    responses={404: {"model": ErrorResponse, "description": "Dataset not found"}},
)
def get_finops_summary(
    dataset_id: Optional[str] = Query(default=None, min_length=3, max_length=64),
    use_synthetic: bool = Query(default=False),
    provider: Optional[CloudProvider] = Query(default=None),
    account_id: Optional[str] = Query(default=None, min_length=1, max_length=128),
    service_name: Optional[str] = Query(default=None, min_length=1, max_length=128),
    region: Optional[str] = Query(default=None, min_length=1, max_length=64),
    start_date: Optional[datetime.date] = Query(default=None),
    end_date: Optional[datetime.date] = Query(default=None),
    _user: AuthenticatedUser = Depends(require_permissions("finops:read")),
    container: APIContainer = Depends(get_container),
) -> FinOpsSummaryResponse:
    """Return cost summary for an imported or explicitly requested synthetic dataset."""
    resolved_id, source, summary = _run_finops(
        lambda: container.finops_service.analyze_costs(
            dataset_id=dataset_id,
            use_synthetic=use_synthetic,
            provider=provider,
            account_id=account_id,
            service_name=service_name,
            region=region,
            start_date=start_date,
            end_date=end_date,
        )
    )
    return FinOpsSummaryResponse(
        dataset_id=resolved_id,
        source=source,  # type: ignore[arg-type]
        summary=summary,
    )


@router.post(
    "/analyze",
    response_model=FinOpsSummaryResponse,
    responses={404: {"model": ErrorResponse, "description": "Dataset not found"}},
)
def analyze_finops_costs(
    payload: FinOpsAnalyzeRequest,
    _user: AuthenticatedUser = Depends(require_permissions_with_csrf("finops:analyze")),
    container: APIContainer = Depends(get_container),
) -> FinOpsSummaryResponse:
    """Run filtered cost analysis on an imported or explicitly requested synthetic dataset."""
    resolved_id, source, summary = _run_finops(
        lambda: container.finops_service.analyze_costs(
            dataset_id=payload.dataset_id,
            use_synthetic=payload.use_synthetic,
            provider=payload.provider,
            account_id=payload.account_id,
            service_name=payload.service_name,
            region=payload.region,
            start_date=payload.start_date,
            end_date=payload.end_date,
        )
    )
    return FinOpsSummaryResponse(
        dataset_id=resolved_id,
        source=source,  # type: ignore[arg-type]
        summary=summary,
    )


@router.get(
    "/anomalies",
    response_model=FinOpsAnomaliesResponse,
    responses={404: {"model": ErrorResponse, "description": "Dataset not found"}},
)
def list_finops_anomalies(
    dataset_id: Optional[str] = Query(default=None, min_length=3, max_length=64),
    use_synthetic: bool = Query(default=False),
    severity: Optional[AnomalySeverity] = Query(default=None),
    service_name: Optional[str] = Query(default=None, min_length=1, max_length=128),
    account_id: Optional[str] = Query(default=None, min_length=1, max_length=128),
    region: Optional[str] = Query(default=None, min_length=1, max_length=64),
    start_date: Optional[datetime.date] = Query(default=None),
    end_date: Optional[datetime.date] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    _user: AuthenticatedUser = Depends(require_permissions("finops:read")),
    container: APIContainer = Depends(get_container),
) -> FinOpsAnomaliesResponse:
    """List detected expenditure anomalies with bounded result count."""
    resolved_id, source, insufficient, summary = _run_finops(
        lambda: container.finops_service.detect_anomalies(
            dataset_id=dataset_id,
            use_synthetic=use_synthetic,
            severity=severity,
            service_name=service_name,
            account_id=account_id,
            region=region,
            start_date=start_date,
            end_date=end_date,
        )
    )
    bounded_summary = summary.model_copy(update={"anomalies": list(summary.anomalies[:limit])})
    return FinOpsAnomaliesResponse(
        dataset_id=resolved_id,
        source=source,  # type: ignore[arg-type]
        insufficient_data=insufficient,
        summary=bounded_summary,
    )


@router.post(
    "/anomalies/detect",
    response_model=FinOpsAnomaliesResponse,
    responses={404: {"model": ErrorResponse, "description": "Dataset not found"}},
)
def detect_finops_anomalies(
    payload: FinOpsAnomalyRequest,
    _user: AuthenticatedUser = Depends(require_permissions_with_csrf("finops:analyze")),
    container: APIContainer = Depends(get_container),
) -> FinOpsAnomaliesResponse:
    """Execute statistical expenditure anomaly detection with custom thresholds."""
    resolved_id, source, insufficient, summary = _run_finops(
        lambda: container.finops_service.detect_anomalies(
            dataset_id=payload.dataset_id,
            use_synthetic=payload.use_synthetic,
            z_score_threshold=payload.z_score_threshold,
            min_observations=payload.min_observations,
            min_absolute_delta=payload.min_absolute_delta,
            min_percentage_increase=payload.min_percentage_increase,
            severity=payload.severity,
            service_name=payload.service_name,
            account_id=payload.account_id,
            region=payload.region,
            start_date=payload.start_date,
            end_date=payload.end_date,
        )
    )
    return FinOpsAnomaliesResponse(
        dataset_id=resolved_id,
        source=source,  # type: ignore[arg-type]
        insufficient_data=insufficient,
        summary=summary,
    )


@router.get(
    "/forecast",
    response_model=FinOpsForecastResponse,
    responses={404: {"model": ErrorResponse, "description": "Dataset not found"}},
)
def get_finops_forecast(
    dataset_id: Optional[str] = Query(default=None, min_length=3, max_length=64),
    use_synthetic: bool = Query(default=False),
    horizon_days: int = Query(default=30, ge=1, le=365),
    method: ForecastMethod = Query(default=ForecastMethod.LINEAR_REGRESSION),
    service_name: Optional[str] = Query(default=None, min_length=1, max_length=128),
    account_id: Optional[str] = Query(default=None, min_length=1, max_length=128),
    region: Optional[str] = Query(default=None, min_length=1, max_length=64),
    _user: AuthenticatedUser = Depends(require_permissions("finops:read")),
    container: APIContainer = Depends(get_container),
) -> FinOpsForecastResponse:
    """Generate bounded expenditure forecast using historical or explicit synthetic data."""
    max_days = container.settings.finops_api_max_forecast_days
    if horizon_days > max_days:
        raise APIHTTPError(
            status_code=422,
            code="VALIDATION_ERROR",
            message=f"horizon_days ({horizon_days}) exceeds maximum allowed ({max_days}).",
        )

    resolved_id, source, insufficient, summary, forecast = _run_finops(
        lambda: container.finops_service.forecast_costs(
            dataset_id=dataset_id,
            use_synthetic=use_synthetic,
            horizon_days=horizon_days,
            method=method,
            service_name=service_name,
            account_id=account_id,
            region=region,
        )
    )
    return FinOpsForecastResponse(
        dataset_id=resolved_id,
        source=source,  # type: ignore[arg-type]
        horizon_days=horizon_days,
        method=method,
        insufficient_data=insufficient,
        summary=summary,
        forecast=forecast,
    )


@router.get("/recommendations", response_model=FinOpsRecommendationsResponse)
def get_finops_recommendations(
    use_synthetic: bool = Query(default=False),
    provider: Optional[CloudProvider] = Query(default=None),
    category: Optional[ResourceCategory] = Query(default=None),
    region: Optional[str] = Query(default=None, min_length=1, max_length=64),
    min_savings: float = Query(default=0.0, ge=0.0),
    risk_limit: Optional[OptimizationRisk] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    _user: AuthenticatedUser = Depends(require_permissions("finops:read")),
    container: APIContainer = Depends(get_container),
) -> FinOpsRecommendationsResponse:
    """Return bounded resource optimization recommendations without fabricating utilization."""
    source, available, summary = _run_finops(
        lambda: container.finops_service.optimize_inventory(
            use_synthetic=use_synthetic,
            provider=provider,
            category=category,
            region=region,
            min_savings=min_savings,
            risk_limit=risk_limit,
        )
    )
    bounded_summary = summary.model_copy(
        update={"recommendations": list(summary.recommendations[:limit])}
    )
    return FinOpsRecommendationsResponse(
        source=source,  # type: ignore[arg-type]
        inventory_available=available,
        provider=provider,
        category=category,
        risk_limit=risk_limit,
        summary=bounded_summary,
    )
