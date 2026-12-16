# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Focused unit tests for FinOpsService, configuration bounds, schemas, and APIContainer wiring."""

import datetime
import json
from pathlib import Path
import threading

import pytest

from devops_ai.api.deps import APIContainer
from devops_ai.api.finops_service import FinOpsService
from devops_ai.api.schemas import FinOpsAnalyzeRequest, FinOpsAnomalyRequest
from devops_ai.core.config import Settings
from devops_ai.core.exceptions import BillingDataError
from devops_ai.finops.models import (
    CloudProvider,
    CloudResource,
    ForecastMethod,
    ResourceCategory,
    ResourceUtilization,
)

_SAMPLE_CSV = (
    "provider,account_id,service_name,resource_id,region,cost,currency,start_time,end_time\n"
    "aws,111122223333,AmazonEC2,i-001,us-east-1,120.50,USD,2026-12-01T00:00:00Z,2026-12-01T23:59:59Z\n"
    "gcp,proj-demo,CloudRun,svc-001,us-central1,45.25,USD,2026-12-02T00:00:00Z,2026-12-02T23:59:59Z\n"
)

_SAMPLE_JSON = json.dumps(
    [
        {
            "provider": "aws",
            "account_id": "111122223333",
            "service_name": "AmazonS3",
            "resource_id": "bucket-logs",
            "region": "us-east-1",
            "cost": 35.0,
            "currency": "USD",
            "start_time": "2026-12-03T00:00:00Z",
            "end_time": "2026-12-03T23:59:59Z",
        }
    ]
)


def _make_settings(**overrides) -> Settings:
    return Settings(app_env="testing", **overrides)


def test_finops_config_and_schema_validation():
    cfg = _make_settings()
    assert cfg.finops_api_max_upload_bytes == 2_097_152
    assert cfg.finops_api_max_records == 10_000
    assert cfg.finops_api_max_forecast_days == 90
    assert cfg.finops_api_max_stored_datasets == 20

    with pytest.raises(ValueError):
        _make_settings(finops_api_max_upload_bytes=0)
    with pytest.raises(ValueError):
        _make_settings(finops_api_max_records=-1)
    with pytest.raises(ValueError):
        _make_settings(finops_api_max_forecast_days=0)
    with pytest.raises(ValueError):
        _make_settings(finops_api_max_stored_datasets=0)

    with pytest.raises(ValueError):
        FinOpsAnalyzeRequest(
            start_date=datetime.date(2026, 12, 10),
            end_date=datetime.date(2026, 12, 1),
        )
    with pytest.raises(ValueError):
        FinOpsAnomalyRequest(z_score_threshold=0.0)
    with pytest.raises(ValueError):
        FinOpsAnalyzeRequest(unexpected_field="bad")  # type: ignore[call-arg]


def test_finops_billing_import_validation_and_limits():
    svc = FinOpsService(
        settings=_make_settings(
            finops_api_max_upload_bytes=1024,
            finops_api_max_records=2,
        )
    )

    info_csv, sum_csv = svc.import_billing(
        content=_SAMPLE_CSV, file_format="csv", dataset_name="dec_csv"
    )
    assert info_csv.dataset_id.startswith("fin_ds_")
    assert info_csv.record_count == 2
    assert info_csv.source == "imported"
    assert sum_csv.total_cost == pytest.approx(165.75)

    info_json, sum_json = svc.import_billing(
        content=_SAMPLE_JSON, file_format="json", dataset_name="dec_json"
    )
    assert info_json.dataset_id != info_csv.dataset_id
    assert info_json.record_count == 1
    assert sum_json.total_cost == pytest.approx(35.0)

    # Empty, malformed, unsupported format
    with pytest.raises(BillingDataError):
        svc.import_billing(content="   ", file_format="csv")
    with pytest.raises(BillingDataError):
        svc.import_billing(content="not,valid,csv", file_format="csv")
    with pytest.raises(BillingDataError):
        svc.import_billing(content="{bad json", file_format="json")
    with pytest.raises(BillingDataError):
        svc.import_billing(content=_SAMPLE_CSV, file_format="xml")

    # Upload-size enforcement
    with pytest.raises(BillingDataError, match="exceeds maximum allowed"):
        svc.import_billing(content="x" * 2048, file_format="csv")

    # Record-limit enforcement (3 records > max_records=2)
    three_rows = _SAMPLE_CSV + (
        "aws,111122223333,AmazonRDS,db-01,us-east-1,80.0,USD,2026-12-03T00:00:00Z,2026-12-03T23:59:59Z\n"
    )
    with pytest.raises(BillingDataError, match="maximum allowed limit of 2 records"):
        svc.import_billing(content=three_rows, file_format="csv")


def test_finops_dataset_eviction_isolation_and_thread_safety():
    svc = FinOpsService(settings=_make_settings(finops_api_max_stored_datasets=2))

    d1, _ = svc.import_billing(content=_SAMPLE_JSON, file_format="json", dataset_name="d1")
    d2, _ = svc.import_billing(content=_SAMPLE_JSON, file_format="json", dataset_name="d2")
    d3, _ = svc.import_billing(content=_SAMPLE_JSON, file_format="json", dataset_name="d3")

    # FIFO eviction: d1 evicted, d2 & d3 retained
    with pytest.raises(BillingDataError, match="not found or was evicted"):
        svc.get_dataset(d1.dataset_id)
    assert svc.get_dataset(d2.dataset_id).dataset_name == "d2"
    assert [d.dataset_id for d in svc.list_datasets()] == [d3.dataset_id, d2.dataset_id]

    # Returned dataset info is a copy, mutating it does not mutate internal state
    copy_info = svc.get_dataset(d2.dataset_id)
    copy_info.dataset_name = "tampered"
    assert svc.get_dataset(d2.dataset_id).dataset_name == "d2"

    # Unknown / invalid IDs
    with pytest.raises(BillingDataError):
        svc.get_dataset("../bad")
    with pytest.raises(BillingDataError):
        svc.get_dataset("fin_ds_000000000000")

    # Concurrent imports maintain bounded capacity
    errors: list[Exception] = []

    def _worker(idx: int) -> None:
        try:
            svc.import_billing(content=_SAMPLE_JSON, file_format="json", dataset_name=f"t{idx}")
        except Exception as exc:  # pragma: no cover - defensive
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)
    assert not errors
    assert len(svc.list_datasets()) == 2


def test_finops_analysis_anomalies_forecast_and_synthetic_isolation():
    svc = FinOpsService(settings=_make_settings(finops_api_max_forecast_days=30))

    # Empty state does NOT silently substitute synthetic data
    ds_id, source, empty_sum = svc.analyze_costs()
    assert ds_id is None
    assert source == "empty"
    assert empty_sum.total_records == 0

    # Import CSV dataset and filter by provider & date
    info, _ = svc.import_billing(content=_SAMPLE_CSV, file_format="csv")
    _, src_imp, aws_sum = svc.analyze_costs(
        dataset_id=info.dataset_id,
        provider=CloudProvider.AWS,
        start_date=datetime.date(2026, 12, 1),
        end_date=datetime.date(2026, 12, 1),
    )
    assert src_imp == "imported"
    assert aws_sum.total_records == 1
    assert aws_sum.total_cost == pytest.approx(120.50)

    # Insufficient data handling on 2-day dataset for anomaly & forecast
    _, _, insufficient_anom, anom_sum = svc.detect_anomalies(
        dataset_id=info.dataset_id, min_observations=7
    )
    assert insufficient_anom is True
    assert anom_sum.total_anomalies == 0

    _, _, insufficient_fc, _, fc = svc.forecast_costs(
        dataset_id=info.dataset_id, horizon_days=7, method=ForecastMethod.LINEAR_REGRESSION
    )
    assert insufficient_fc is True
    assert fc.points == []

    # Horizon bounds enforced
    with pytest.raises(BillingDataError, match="between 1 and 30"):
        svc.forecast_costs(use_synthetic=True, horizon_days=31)
    with pytest.raises(BillingDataError, match="between 1 and 30"):
        svc.forecast_costs(use_synthetic=True, horizon_days=0)

    # Explicit synthetic dataset works for anomalies & forecast
    _, syn_src, syn_insuff_anom, syn_anom = svc.detect_anomalies(use_synthetic=True)
    assert syn_src == "synthetic_demo"
    assert syn_insuff_anom is False
    assert syn_anom.total_anomalies >= 1

    _, syn_fc_src, syn_insuff_fc, syn_fc_sum, syn_fc = svc.forecast_costs(
        use_synthetic=True, horizon_days=14
    )
    assert syn_fc_src == "synthetic_demo"
    assert syn_insuff_fc is False
    assert len(syn_fc.points) == 14
    assert syn_fc_sum.horizon_days == 14


def test_finops_optimization_and_security_sanitization(tmp_path: Path):
    svc = FinOpsService(settings=_make_settings(dashboard_db_path=str(tmp_path / "fin.db")))

    # Missing inventory returns empty without fabricating utilization
    opt_src, avail, empty_opt = svc.optimize_inventory()
    assert opt_src == "empty"
    assert avail is False
    assert empty_opt.recommendations_count == 0

    # Explicit synthetic inventory
    syn_src, syn_avail, syn_opt = svc.optimize_inventory(use_synthetic=True)
    assert syn_src == "synthetic_demo"
    assert syn_avail is True
    assert syn_opt.recommendations_count >= 1

    # Explicit provided inventory + utilization
    res = CloudResource(
        resource_id="i-idle-01",
        resource_name="idle-worker",
        provider=CloudProvider.AWS,
        account_id="111122223333",
        service_name="AmazonEC2",
        category=ResourceCategory.COMPUTE,
        region="us-east-1",
        monthly_cost=100.0,
    )
    util = [
        ResourceUtilization(
            resource_id="i-idle-01",
            service_name="AmazonEC2",
            timestamp=datetime.datetime(2026, 12, 1, idx, 0, tzinfo=datetime.timezone.utc),
            avg_cpu_pct=1.5,
            avg_memory_pct=4.0,
        )
        for idx in range(12)
    ]
    prov_src, prov_avail, prov_opt = svc.optimize_inventory(
        resources=[res], utilization_map={"i-idle-01": util}
    )
    assert prov_src == "provided"
    assert prov_avail is True
    assert prov_opt.recommendations_count >= 1

    # Host paths & secrets scrubbed in parser error messages
    bad_json = json.dumps(
        [
            {
                "provider": "aws",
                "account_id": "111",
                "service_name": "EC2",
                "cost": 10.0,
                "start_time": "bad at C:\\secret\\billing.csv sk-ant-secret-key-999999",
                "end_time": "2026-12-01T23:59:59Z",
            }
        ]
    )
    with pytest.raises(BillingDataError) as exc_info:
        svc.import_billing(content=bad_json, file_format="json")
    assert "billing.csv" not in str(exc_info.value)
    assert "sk-ant-secret-key-999999" not in str(exc_info.value)

    # APIContainer wiring check
    container = APIContainer.build(_make_settings(dashboard_db_path=str(tmp_path / "app.db")))
    try:
        assert isinstance(container.finops_service, FinOpsService)
    finally:
        container.close()
