# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Thread-safe application service wrapping the FinOps analytics engine for the API.

Note on persistence and async execution:
- Imported billing datasets are stored in a bounded in-memory OrderedDict cache
  (evicting the oldest entry once ``finops_api_max_stored_datasets`` is reached).
  In-memory datasets do not survive process restarts.
- Imports are bounded synchronously by ``finops_api_max_upload_bytes`` and
  ``finops_api_max_records``; background JobManager integration is deferred to a
  subsequent phase.
"""

from collections import OrderedDict
from dataclasses import dataclass
import datetime
import re
import threading
from typing import Dict, List, Optional, Tuple
import uuid

from devops_ai.api.db import AuditLogRepository
from devops_ai.api.schemas import FinOpsDatasetInfo
from devops_ai.api.security import strip_host_paths
from devops_ai.core.config import Settings
from devops_ai.core.exceptions import BillingDataError
from devops_ai.core.logging import scrub_secrets
from devops_ai.finops.analyzer import CostAnalyzer
from devops_ai.finops.anomaly import CostAnomalyDetector
from devops_ai.finops.forecast import CostForecaster
from devops_ai.finops.importer import (
    get_synthetic_anomaly_and_forecast_dataset,
    get_synthetic_billing_dataset,
    get_synthetic_resource_inventory,
    parse_billing_records_from_csv,
    parse_billing_records_from_json,
)
from devops_ai.finops.models import (
    AnomalySeverity,
    AnomalySummary,
    BillingRecord,
    CloudProvider,
    CloudResource,
    CostForecast,
    CostSummary,
    ForecastMethod,
    ForecastSummary,
    OptimizationRisk,
    OptimizationSummary,
    ResourceCategory,
    ResourceUtilization,
)
from devops_ai.finops.optimizer import ResourceOptimizer

_DATASET_ID_RE = re.compile(r"^fin_ds_[a-f0-9]{12}$")


@dataclass
class _StoredDataset:
    info: FinOpsDatasetInfo
    records: List[BillingRecord]


def _safe_error_text(exc: Exception) -> str:
    return strip_host_paths(scrub_secrets(str(exc)))


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _validate_dataset_id(dataset_id: str) -> str:
    cleaned = dataset_id.strip()
    if not _DATASET_ID_RE.fullmatch(cleaned):
        raise BillingDataError("Invalid FinOps dataset identifier format.", source="finops_api")
    return cleaned


class FinOpsService:
    """Coordinates bounded billing import, dataset caching, analysis, anomalies, forecasting, and optimization."""

    def __init__(
        self,
        *,
        settings: Settings,
        audit_logs: Optional[AuditLogRepository] = None,
    ) -> None:
        self.settings = settings
        self.audit_logs = audit_logs
        self._lock = threading.RLock()
        self._datasets: OrderedDict[str, _StoredDataset] = OrderedDict()
        self._analyzer = CostAnalyzer()
        self._optimizer = ResourceOptimizer()

    def _resolve_records(
        self,
        *,
        dataset_id: Optional[str] = None,
        use_synthetic: bool = False,
        for_forecast_or_anomaly: bool = False,
    ) -> Tuple[Optional[str], str, List[BillingRecord]]:
        if dataset_id is not None and use_synthetic:
            raise BillingDataError(
                "Specify either dataset_id or use_synthetic=True, not both.",
                source="finops_api",
            )
        if use_synthetic:
            records = (
                get_synthetic_anomaly_and_forecast_dataset()
                if for_forecast_or_anomaly
                else get_synthetic_billing_dataset()
            )
            return None, "synthetic_demo", list(records)

        with self._lock:
            if dataset_id is not None:
                clean_id = _validate_dataset_id(dataset_id)
                entry = self._datasets.get(clean_id)
                if entry is None:
                    raise BillingDataError(
                        f"FinOps dataset '{clean_id}' was not found or was evicted.",
                        source="finops_api",
                    )
                return clean_id, "imported", list(entry.records)

            if not self._datasets:
                return None, "empty", []

            latest_id = next(reversed(self._datasets))
            return latest_id, "imported", list(self._datasets[latest_id].records)

    def import_billing(
        self,
        *,
        content: str,
        file_format: str,
        dataset_name: Optional[str] = None,
        actor_user_id: Optional[str] = None,
    ) -> Tuple[FinOpsDatasetInfo, CostSummary]:
        """Parse, bound-check, and store CSV/JSON billing records in memory."""
        if not isinstance(content, str) or not content.strip():
            raise BillingDataError("Billing import content cannot be empty.", source="finops_api")

        encoded_bytes = len(content.encode("utf-8"))
        if encoded_bytes > self.settings.finops_api_max_upload_bytes:
            raise BillingDataError(
                f"Billing payload ({encoded_bytes} bytes) exceeds maximum allowed "
                f"({self.settings.finops_api_max_upload_bytes} bytes).",
                source="finops_api",
            )

        fmt = file_format.strip().lower()
        max_records = self.settings.finops_api_max_records
        try:
            if fmt == "csv":
                records, detected_schema = parse_billing_records_from_csv(
                    content, max_records=max_records + 1
                )
            elif fmt == "json":
                records, detected_schema = parse_billing_records_from_json(
                    content, max_records=max_records + 1
                )
            else:
                raise BillingDataError(
                    f"Unsupported billing format '{fmt}'. Use 'csv' or 'json'.",
                    source="finops_api",
                )
        except BillingDataError as exc:
            raise BillingDataError(_safe_error_text(exc), source="finops_api") from exc

        if len(records) > max_records:
            raise BillingDataError(
                f"Billing dataset exceeds maximum allowed limit of {max_records} records.",
                source="finops_api",
            )

        summary = self._analyzer.summarize(records)
        dataset_id = f"fin_ds_{uuid.uuid4().hex[:12]}"
        safe_name = (dataset_name or f"billing-{fmt}").strip()[:120] or f"billing-{fmt}"
        info = FinOpsDatasetInfo(
            dataset_id=dataset_id,
            dataset_name=safe_name,
            source="imported",
            detected_schema=detected_schema,
            record_count=len(records),
            currency=summary.currency,
            period_start=summary.period_start.isoformat() if summary.period_start else None,
            period_end=summary.period_end.isoformat() if summary.period_end else None,
            created_at=_utc_now_iso(),
        )

        with self._lock:
            while len(self._datasets) >= self.settings.finops_api_max_stored_datasets:
                self._datasets.popitem(last=False)
            self._datasets[dataset_id] = _StoredDataset(info=info, records=list(records))

        if self.audit_logs is not None and actor_user_id:
            self.audit_logs.record(
                actor_user_id=actor_user_id,
                action="finops.billing.import",
                resource_type="finops_dataset",
                resource_id=dataset_id,
                outcome="success",
                detail=f"format={fmt} records={len(records)}",
            )

        return info.model_copy(deep=True), summary

    def list_datasets(self) -> List[FinOpsDatasetInfo]:
        """Return snapshots of currently cached in-memory datasets (newest first)."""
        with self._lock:
            return [entry.info.model_copy(deep=True) for entry in reversed(self._datasets.values())]

    def get_dataset(self, dataset_id: str) -> FinOpsDatasetInfo:
        """Retrieve metadata for a cached dataset by opaque ID."""
        clean_id = _validate_dataset_id(dataset_id)
        with self._lock:
            entry = self._datasets.get(clean_id)
            if entry is None:
                raise BillingDataError(
                    f"FinOps dataset '{clean_id}' was not found or was evicted.",
                    source="finops_api",
                )
            return entry.info.model_copy(deep=True)

    def analyze_costs(
        self,
        *,
        dataset_id: Optional[str] = None,
        use_synthetic: bool = False,
        provider: Optional[CloudProvider] = None,
        account_id: Optional[str] = None,
        service_name: Optional[str] = None,
        region: Optional[str] = None,
        start_date: Optional[datetime.date] = None,
        end_date: Optional[datetime.date] = None,
    ) -> Tuple[Optional[str], str, CostSummary]:
        """Aggregate costs for an imported or explicitly requested synthetic dataset."""
        if start_date and end_date and start_date > end_date:
            raise BillingDataError(
                "start_date must not be later than end_date.", source="finops_api"
            )

        resolved_id, source, records = self._resolve_records(
            dataset_id=dataset_id,
            use_synthetic=use_synthetic,
            for_forecast_or_anomaly=False,
        )
        if not records:
            return resolved_id, source, self._analyzer.summarize([])

        if provider is not None:
            records = [r for r in records if r.provider == provider]
        filtered = self._analyzer.filter_records(
            records,
            service=service_name,
            account=account_id,
            region=region,
            start_date=start_date,
            end_date=end_date,
        )
        summary = self._analyzer.summarize(filtered)
        return resolved_id, source, summary

    def detect_anomalies(
        self,
        *,
        dataset_id: Optional[str] = None,
        use_synthetic: bool = False,
        z_score_threshold: float = 2.5,
        min_observations: int = 7,
        min_absolute_delta: float = 10.0,
        min_percentage_increase: float = 20.0,
        severity: Optional[AnomalySeverity] = None,
        service_name: Optional[str] = None,
        account_id: Optional[str] = None,
        region: Optional[str] = None,
        start_date: Optional[datetime.date] = None,
        end_date: Optional[datetime.date] = None,
    ) -> Tuple[Optional[str], str, bool, AnomalySummary]:
        """Detect statistical expenditure anomalies using CostAnomalyDetector."""
        if start_date and end_date and start_date > end_date:
            raise BillingDataError(
                "start_date must not be later than end_date.", source="finops_api"
            )

        resolved_id, source, records = self._resolve_records(
            dataset_id=dataset_id,
            use_synthetic=use_synthetic,
            for_forecast_or_anomaly=True,
        )
        detector = CostAnomalyDetector(
            z_score_threshold=z_score_threshold,
            min_observations=min_observations,
            min_absolute_delta=min_absolute_delta,
            min_percentage_increase=min_percentage_increase,
        )
        summary = detector.detect_anomalies(
            records,
            service_filter=service_name,
            account_filter=account_id,
            region_filter=region,
            severity_filter=severity,
            start_date=start_date,
            end_date=end_date,
        )
        unique_days = len({r.start_time.date() for r in records})
        insufficient = unique_days < min_observations
        return resolved_id, source, insufficient, summary

    def forecast_costs(
        self,
        *,
        dataset_id: Optional[str] = None,
        use_synthetic: bool = False,
        horizon_days: int = 30,
        method: ForecastMethod = ForecastMethod.LINEAR_REGRESSION,
        service_name: Optional[str] = None,
        account_id: Optional[str] = None,
        region: Optional[str] = None,
    ) -> Tuple[Optional[str], str, bool, ForecastSummary, CostForecast]:
        """Generate bounded expenditure forecasts using CostForecaster."""
        max_days = self.settings.finops_api_max_forecast_days
        if horizon_days < 1 or horizon_days > max_days:
            raise BillingDataError(
                f"horizon_days must be between 1 and {max_days}.",
                source="finops_api",
            )

        resolved_id, source, records = self._resolve_records(
            dataset_id=dataset_id,
            use_synthetic=use_synthetic,
            for_forecast_or_anomaly=True,
        )
        forecaster = CostForecaster(default_horizon_days=horizon_days)
        forecast = forecaster.forecast(
            records,
            horizon_days=horizon_days,
            method=method,
            service_filter=service_name,
            account_filter=account_id,
            region_filter=region,
        )
        summary = forecaster.summarize_forecast(forecast)
        insufficient = len(forecast.points) == 0
        return resolved_id, source, insufficient, summary, forecast

    def optimize_inventory(
        self,
        *,
        resources: Optional[List[CloudResource]] = None,
        utilization_map: Optional[Dict[str, List[ResourceUtilization]]] = None,
        use_synthetic: bool = False,
        provider: Optional[CloudProvider] = None,
        category: Optional[ResourceCategory] = None,
        region: Optional[str] = None,
        min_savings: float = 0.0,
        risk_limit: Optional[OptimizationRisk] = None,
    ) -> Tuple[str, bool, OptimizationSummary]:
        """Generate optimization recommendations without fabricating utilization from billing."""
        if resources is not None and use_synthetic:
            raise BillingDataError(
                "Specify either explicit resources or use_synthetic=True, not both.",
                source="finops_api",
            )

        if use_synthetic:
            syn_resources, syn_util = get_synthetic_resource_inventory()
            summary = self._optimizer.optimize_inventory(
                syn_resources,
                syn_util,
                provider_filter=provider,
                category_filter=category,
                region_filter=region,
                min_savings=min_savings,
                risk_limit=risk_limit,
            )
            return "synthetic_demo", True, summary

        if not resources:
            empty_summary = self._optimizer.optimize_inventory([], {})
            return "empty", False, empty_summary

        summary = self._optimizer.optimize_inventory(
            list(resources),
            dict(utilization_map or {}),
            provider_filter=provider,
            category_filter=category,
            region_filter=region,
            min_savings=min_savings,
            risk_limit=risk_limit,
        )
        return "provided", True, summary
