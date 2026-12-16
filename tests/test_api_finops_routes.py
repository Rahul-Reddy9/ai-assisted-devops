# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Comprehensive integration, RBAC, CSRF, bounds, and security tests for /api/v1/finops (Phase 14.3)."""

import json
from pathlib import Path
from typing import Any, Dict

from fastapi.testclient import TestClient
from pydantic import SecretStr

from devops_ai.api.app import create_app
from devops_ai.api.db import UserRepository
from devops_ai.core.config import Settings

TRUSTED_ORIGIN = "http://127.0.0.1:3001"
TRUSTED_HEADERS = {"Origin": TRUSTED_ORIGIN}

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


def _make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    defaults: Dict[str, Any] = dict(
        app_env="testing",
        dashboard_db_path=str(tmp_path / "dashboard.db"),
        dashboard_session_secret=SecretStr("k" * 40),
        api_cors_origins=[TRUSTED_ORIGIN, "http://localhost:3001"],
        devops_ai_admin_username="rootadmin",
        devops_ai_admin_password=SecretStr("AdminPassw0rd!987"),
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _login(client: TestClient, username: str, password: str) -> Dict[str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
        headers=TRUSTED_HEADERS,
    )
    assert resp.status_code == 200
    return {**TRUSTED_HEADERS, "X-CSRF-Token": str(resp.json()["csrf_token"])}


def test_finops_routes_registration_auth_rbac_csrf_and_origin(tmp_path: Path):
    app = create_app(_make_settings(tmp_path))

    with TestClient(app) as client:
        UserRepository(app.state.container.db).create_user(
            "fin_viewer", "ViewerPass!1234", role="viewer"
        )
        UserRepository(app.state.container.db).create_user(
            "fin_op", "OperatorPass!1234", role="operator"
        )

        # F1: OpenAPI route registration & no duplicates
        openapi_resp = client.get("/api/v1/openapi.json")
        assert openapi_resp.status_code == 200
        paths = openapi_resp.json()["paths"]
        expected_paths = {
            "/api/v1/finops/billing/import",
            "/api/v1/finops/summary",
            "/api/v1/finops/analyze",
            "/api/v1/finops/anomalies",
            "/api/v1/finops/anomalies/detect",
            "/api/v1/finops/forecast",
            "/api/v1/finops/recommendations",
        }
        assert expected_paths.issubset(set(paths.keys()))

        # F2: Unauthenticated GET & POST -> 401
        for get_path in (
            "/api/v1/finops/summary",
            "/api/v1/finops/anomalies",
            "/api/v1/finops/forecast",
            "/api/v1/finops/recommendations",
        ):
            r = client.get(get_path)
            assert r.status_code == 401
            assert r.headers.get("Cache-Control") == "no-store"

        for post_path in (
            "/api/v1/finops/billing/import",
            "/api/v1/finops/analyze",
            "/api/v1/finops/anomalies/detect",
        ):
            r = client.post(post_path, json={}, headers=TRUSTED_HEADERS)
            assert r.status_code == 401
            assert r.headers.get("Cache-Control") == "no-store"

        # F3: Viewer can read GETs, but receives 403 on all POSTs
        viewer_headers = _login(client, "fin_viewer", "ViewerPass!1234")
        for get_path in (
            "/api/v1/finops/summary",
            "/api/v1/finops/anomalies",
            "/api/v1/finops/forecast",
            "/api/v1/finops/recommendations",
        ):
            r = client.get(get_path)
            assert r.status_code == 200
            assert r.headers.get("Cache-Control") == "no-store"

        assert (
            client.post(
                "/api/v1/finops/billing/import",
                json={"file_format": "csv", "content": _SAMPLE_CSV},
                headers=viewer_headers,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/finops/analyze",
                json={"use_synthetic": True},
                headers=viewer_headers,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/finops/anomalies/detect",
                json={"use_synthetic": True},
                headers=viewer_headers,
            ).status_code
            == 403
        )

        # F4: Operator CSRF & Origin checks
        op_headers = _login(client, "fin_op", "OperatorPass!1234")
        assert (
            client.post(
                "/api/v1/finops/analyze",
                json={"use_synthetic": True},
                headers=TRUSTED_HEADERS,
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/finops/analyze",
                json={"use_synthetic": True},
                headers={**TRUSTED_HEADERS, "X-CSRF-Token": "wrong-csrf"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/finops/analyze",
                json={"use_synthetic": True},
                headers={
                    "Origin": "https://evil.example",
                    "X-CSRF-Token": op_headers["X-CSRF-Token"],
                },
            ).status_code
            == 403
        )

        ok_op = client.post(
            "/api/v1/finops/analyze",
            json={"use_synthetic": True},
            headers=op_headers,
        )
        assert ok_op.status_code == 200
        assert ok_op.headers.get("Cache-Control") == "no-store"
        assert ok_op.json()["source"] == "synthetic_demo"


def test_finops_import_summary_anomalies_forecast_recommendations_and_security(tmp_path: Path):
    app = create_app(
        _make_settings(
            tmp_path,
            finops_api_max_upload_bytes=2048,
            finops_api_max_records=2,
            finops_api_max_forecast_days=15,
        )
    )

    with TestClient(app) as client:
        headers = _login(client, "rootadmin", "AdminPassw0rd!987")

        # Empty state never substitutes synthetic data
        empty_sum = client.get("/api/v1/finops/summary")
        assert empty_sum.status_code == 200
        assert empty_sum.json()["source"] == "empty"
        assert empty_sum.json()["summary"]["total_records"] == 0

        # F5: Valid CSV & JSON imports
        imp_csv = client.post(
            "/api/v1/finops/billing/import",
            json={"file_format": "csv", "content": _SAMPLE_CSV, "dataset_name": "dec_csv"},
            headers=headers,
        )
        assert imp_csv.status_code == 200
        assert imp_csv.headers.get("Cache-Control") == "no-store"
        ds_id = imp_csv.json()["dataset"]["dataset_id"]
        assert ds_id.startswith("fin_ds_")
        assert imp_csv.json()["dataset"]["record_count"] == 2

        imp_json = client.post(
            "/api/v1/finops/billing/import",
            json={"file_format": "json", "content": _SAMPLE_JSON, "dataset_name": "dec_json"},
            headers=headers,
        )
        assert imp_json.status_code == 200
        assert imp_json.json()["dataset"]["record_count"] == 1

        # Empty, malformed, unsupported format, record limit, oversize -> 422 / 413
        assert (
            client.post(
                "/api/v1/finops/billing/import",
                json={"file_format": "csv", "content": "   "},
                headers=headers,
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/finops/billing/import",
                json={"file_format": "json", "content": "{bad"},
                headers=headers,
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/v1/finops/billing/import",
                json={"file_format": "xml", "content": "<xml/>"},
                headers=headers,
            ).status_code
            == 422
        )

        three_rows = _SAMPLE_CSV + (
            "aws,111122223333,AmazonRDS,db-01,us-east-1,80.0,USD,2026-12-03T00:00:00Z,2026-12-03T23:59:59Z\n"
        )
        rec_limit_resp = client.post(
            "/api/v1/finops/billing/import",
            json={"file_format": "csv", "content": three_rows},
            headers=headers,
        )
        assert rec_limit_resp.status_code == 422

        oversize_resp = client.post(
            "/api/v1/finops/billing/import",
            json={"file_format": "csv", "content": "a" * 2500},
            headers=headers,
        )
        assert oversize_resp.status_code == 413
        assert oversize_resp.headers.get("Cache-Control") == "no-store"

        # F6: Summary filters, invalid dates -> 422, unknown dataset -> 404
        filtered_sum = client.get(
            f"/api/v1/finops/summary?dataset_id={ds_id}&provider=aws&start_date=2026-12-01&end_date=2026-12-01"
        )
        assert filtered_sum.status_code == 200
        assert filtered_sum.json()["summary"]["total_records"] == 1
        assert filtered_sum.json()["summary"]["total_cost"] == 120.5

        assert (
            client.post(
                "/api/v1/finops/analyze",
                json={"start_date": "2026-12-10", "end_date": "2026-12-01"},
                headers=headers,
            ).status_code
            == 422
        )
        unknown_ds = client.get("/api/v1/finops/summary?dataset_id=fin_ds_000000000000")
        assert unknown_ds.status_code == 404
        assert unknown_ds.headers.get("Cache-Control") == "no-store"

        # F7: Anomalies listing, detection, invalid threshold -> 422, insufficient data
        insuff_anom = client.get(f"/api/v1/finops/anomalies?dataset_id={ds_id}&limit=10")
        assert insuff_anom.status_code == 200
        assert insuff_anom.json()["insufficient_data"] is True

        syn_anom = client.post(
            "/api/v1/finops/anomalies/detect",
            json={"use_synthetic": True, "z_score_threshold": 2.0},
            headers=headers,
        )
        assert syn_anom.status_code == 200
        assert syn_anom.json()["source"] == "synthetic_demo"
        assert syn_anom.json()["summary"]["total_anomalies"] >= 1

        assert (
            client.post(
                "/api/v1/finops/anomalies/detect",
                json={"use_synthetic": True, "z_score_threshold": -1.0},
                headers=headers,
            ).status_code
            == 422
        )

        # F8: Forecast horizons (min=1, max=15, >max -> 422, insufficient data)
        assert (
            client.get("/api/v1/finops/forecast?use_synthetic=true&horizon_days=1").status_code
            == 200
        )
        fc_max = client.get("/api/v1/finops/forecast?use_synthetic=true&horizon_days=15")
        assert fc_max.status_code == 200
        assert len(fc_max.json()["forecast"]["points"]) == 15
        assert (
            client.get("/api/v1/finops/forecast?use_synthetic=true&horizon_days=16").status_code
            == 422
        )

        fc_insuff = client.get(f"/api/v1/finops/forecast?dataset_id={ds_id}&horizon_days=7")
        assert fc_insuff.status_code == 200
        assert fc_insuff.json()["insufficient_data"] is True
        assert fc_insuff.json()["forecast"]["points"] == []

        # F9: Optimization recommendations (empty vs explicit synthetic, bounded limit)
        empty_rec = client.get("/api/v1/finops/recommendations")
        assert empty_rec.status_code == 200
        assert empty_rec.json()["source"] == "empty"
        assert empty_rec.json()["inventory_available"] is False

        syn_rec = client.get("/api/v1/finops/recommendations?use_synthetic=true&limit=2")
        assert syn_rec.status_code == 200
        assert syn_rec.json()["source"] == "synthetic_demo"
        assert syn_rec.json()["inventory_available"] is True
        assert len(syn_rec.json()["summary"]["recommendations"]) <= 2

        # F10: No host path or secret leakage on parser error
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
        err_resp = client.post(
            "/api/v1/finops/billing/import",
            json={"file_format": "json", "content": bad_json},
            headers=headers,
        )
        assert err_resp.status_code == 422
        assert err_resp.headers.get("Cache-Control") == "no-store"
        assert "billing.csv" not in err_resp.text
        assert "sk-ant-secret-key-999999" not in err_resp.text
        assert "Traceback" not in err_resp.text
