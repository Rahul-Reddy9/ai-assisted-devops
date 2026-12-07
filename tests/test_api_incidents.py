# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Comprehensive tests for Stage 9.5.2 Incident Backend APIs, RBAC, CSRF, lifecycle, and SQLite v2."""

from concurrent.futures import ThreadPoolExecutor
import datetime
import json
import sqlite3
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import SecretStr

from devops_ai.api.app import create_app
from devops_ai.api.db import LATEST_SCHEMA_VERSION
from devops_ai.core.config import Settings
from devops_ai.core.exceptions import DevOpsAIError, IncidentError, RepositoryLockError
from devops_ai.incident.models import (
    Alert,
    AlertSource,
    Category,
    CorrelatedEvidence,
    Incident,
    IncidentStatus,
    RemediationAction,
    RiskLevel,
    RootCauseHypothesis,
    Severity,
    TimelineEntry,
)
from devops_ai.incident.repository import IncidentRepository

TRUSTED_HEADERS = {"Origin": "http://127.0.0.1:3001"}


def _api_settings(tmp_path, **overrides) -> Settings:
    defaults = dict(
        app_env="testing",
        dashboard_db_path=str(tmp_path / "dashboard.db"),
        incident_storage_dir=str(tmp_path / "incidents"),
        dashboard_session_secret=SecretStr("s" * 48),
        api_cors_origins=["http://127.0.0.1:3001"],
        devops_ai_admin_username="adminuser",
        devops_ai_admin_password=SecretStr("AdminPass!12345"),
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _create_user_and_login(
    app, client: TestClient, username: str, password: str, role: str
) -> dict:
    container = app.state.container
    existing = container.users.get_by_username_for_auth(username)
    if existing is None:
        container.users.create_user(username, password, role=role)
    resp = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
        headers=TRUSTED_HEADERS,
    )
    assert resp.status_code == 200
    csrf_token = resp.json()["csrf_token"]
    return {**TRUSTED_HEADERS, "X-CSRF-Token": csrf_token}


def _seed_incident(
    settings: Settings,
    *,
    incident_id: str = "INC-20261206-0001",
    title: str = "API Gateway 5xx spike",
    category: Category = Category.NETWORK,
    severity: Severity = Severity.HIGH,
    status: IncidentStatus = IncidentStatus.DETECTED,
    updated_at: datetime.datetime | None = None,
    created_at: datetime.datetime | None = None,
    components: list[str] | None = None,
    source: AlertSource = AlertSource.LOGS,
    with_evidence: bool = True,
    with_rca: bool = True,
) -> Incident:
    now = datetime.datetime.now(datetime.timezone.utc)
    ts_created = created_at or now
    ts_updated = updated_at or ts_created
    syn_key = "".join(["AIza", "SyFakeUnit", "TestKey123456789012345678"])

    ev = CorrelatedEvidence()
    if with_evidence:
        ev = CorrelatedEvidence(
            evidence_catalog={
                "EVID-LOG-01": f"Upstream auth failed at https://svc:pw99@idp.local/cb?token=qtok99 {syn_key}",
                "EVID-LONG-02": "X" * 3500,
            },
            log_snippets=["ERROR Bearer tok-abc-999 connecting to db:5432 password=secretval"],
            metric_anomalies={"http_5xx_rate": 18.4},
            container_states=[{"name": "gateway", "api_key": "secret-c-key", "state": "CrashLoop"}],
            k8s_events=[{"reason": "BackOff", "message": "Container failed token=k8s_tok_1"}],
            probe_failures=[
                {"probe": "readiness", "endpoint": "https://u:p@svc.local/healthz?key=k"}
            ],
        )

    rca = None
    if with_rca:
        rca = RootCauseHypothesis(
            tier="tier_1_deterministic",
            title="Gateway upstream exhaustion",
            description="Pool exhausted after Bearer rca-tok-1 failure",
            confidence=0.88,
            evidence_refs=["EVID-LOG-01"],
            supporting_evidence=["High 5xx burst observed"],
            inferred_explanations=[],
            contradicting_evidence=[],
            is_confirmed=True,
        )

    inc = Incident(
        incident_id=incident_id,
        version=1,
        title=title,
        category=category,
        severity=severity,
        status=status,
        created_at=ts_created,
        updated_at=ts_updated,
        components_affected=components or ["api-gateway"],
        alerts=[
            Alert(
                alert_id=f"ALT-{incident_id}",
                source=source,
                timestamp=ts_created,
                component=(components or ["api-gateway"])[0],
                message="Error rate breached threshold password=alert_pw_1",
                severity=severity,
                fingerprint=f"fp-{incident_id}",
                raw_data={"raw_secret": "do-not-expose"},
            )
        ],
        timeline=[
            TimelineEntry(
                timestamp=ts_created,
                source=source,
                component=(components or ["api-gateway"])[0],
                event="Incident detected from telemetry stream",
                severity=severity,
            )
        ],
        evidence=ev,
        root_cause=rca,
        recommendations=[
            RemediationAction(
                action_id="ACT-DIAG-1",
                title="Inspect gateway logs",
                description="Check recent pod logs safely.",
                action_type="diagnostic",
                risk_level=RiskLevel.SAFE,
                command="kubectl logs deploy/api-gateway --tail=50",
                verification_step="Confirm 5xx errors stopped.",
            )
        ],
        metadata={
            "cascading_failure": True,
            "cascade_chain": ["api-gateway", "auth-svc"],
            "related_incidents": ["INC-20261206-0000"],
            "root_cause_precedence": "tier_1_deterministic",
            "internal_fs_path": "/var/lib/secrets/private.key",
        },
    )
    repo = IncidentRepository(storage_dir=settings.incident_storage_dir)
    saved = repo.save(inc)
    # Normalize updated_at if caller explicitly supplied custom timestamp for sort/range tests
    if updated_at is not None:
        import json

        data = json.loads(repo.primary_file.read_text(encoding="utf-8"))
        data[saved.incident_id]["updated_at"] = updated_at.isoformat()
        repo.primary_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return saved


def test_incident_listing_filters_pagination_sorting_and_query_layer(tmp_path):
    """Cover empty list, filters, time range, search, sorting, bounds, and SQLite query layer."""
    settings = _api_settings(tmp_path)
    app = create_app(settings)

    with TestClient(app) as client:
        _create_user_and_login(app, client, "viewer1", "ViewerPass!1234", role="viewer")

        # 1. Empty incident list
        empty_resp = client.get("/api/v1/incidents")
        assert empty_resp.status_code == 200
        assert empty_resp.headers.get("cache-control") == "no-store"
        assert empty_resp.json() == {"items": [], "total": 0, "limit": 50, "offset": 0}

        # 2. Seed multiple incidents with varied timestamps, severities, sources, components
        t0 = datetime.datetime(2026, 12, 1, 10, 0, 0, tzinfo=datetime.timezone.utc)
        _seed_incident(
            settings,
            incident_id="INC-LIST-01",
            title="Redis cache OOM",
            category=Category.CONTAINER,
            severity=Severity.CRITICAL,
            status=IncidentStatus.DETECTED,
            created_at=t0,
            updated_at=t0 + datetime.timedelta(hours=1),
            components=["redis-cluster"],
            source=AlertSource.DOCKER,
        )
        _seed_incident(
            settings,
            incident_id="INC-LIST-02",
            title="Postgres slow queries 100%",
            category=Category.APPLICATION,
            severity=Severity.MEDIUM,
            status=IncidentStatus.ANALYZED,
            created_at=t0 + datetime.timedelta(hours=2),
            updated_at=t0 + datetime.timedelta(hours=3),
            components=["postgres-primary"],
            source=AlertSource.METRICS,
        )
        _seed_incident(
            settings,
            incident_id="INC-LIST-03",
            title="Resolved ingress flap",
            category=Category.NETWORK,
            severity=Severity.LOW,
            status=IncidentStatus.RESOLVED,
            created_at=t0 + datetime.timedelta(hours=4),
            updated_at=t0 + datetime.timedelta(hours=5),
            components=["ingress-nginx", "café-gw"],
            source=AlertSource.KUBERNETES,
        )

        # Verify external writes sync into SQLite, then subsequent reads query SQLite without full JSON loads
        all_resp = client.get("/api/v1/incidents?limit=2&offset=0")
        assert all_resp.status_code == 200
        body = all_resp.json()
        assert body["total"] == 3
        assert len(body["items"]) == 2
        assert [i["incident_id"] for i in body["items"]] == ["INC-LIST-03", "INC-LIST-02"]

        with (
            patch.object(
                app.state.container.incident_service.incident_repo,
                "list_all",
                side_effect=AssertionError(
                    "Should query SQLite index rather than loading full JSON"
                ),
            ),
            patch.object(
                app.state.container.incident_service.incident_repo,
                "list_all_with_present_keys",
                side_effect=AssertionError(
                    "Should query SQLite index rather than loading full JSON"
                ),
            ),
        ):
            page2 = client.get("/api/v1/incidents?limit=2&offset=2")
            assert page2.status_code == 200
            assert [i["incident_id"] for i in page2.json()["items"]] == ["INC-LIST-01"]

        # component filter rejects JSON delimiter false positives, skips whitespace-only, matches UTF-8
        assert client.get('/api/v1/incidents?component="').json()["total"] == 0
        assert client.get("/api/v1/incidents?component=[").json()["total"] == 0
        assert client.get("/api/v1/incidents?component=%20%20").json()["total"] == 3
        cafe = client.get("/api/v1/incidents?component=café").json()
        assert cafe["total"] == 1 and cafe["items"][0]["incident_id"] == "INC-LIST-03"
        assert client.get("/api/v1/incidents?category=CONTAINER").json()["total"] == 1
        assert [
            i["incident_id"]
            for i in client.get("/api/v1/incidents?sort_by=created_at&sort_order=asc").json()[
                "items"
            ]
        ] == ["INC-LIST-01", "INC-LIST-02", "INC-LIST-03"]
        assert client.get("/api/v1/incidents?limit=2&offset=10").json()["items"] == []

        # Filters: severity, status, active_only, source, component, search (including SQL LIKE wildcard '%')
        assert client.get("/api/v1/incidents?severity=CRITICAL").json()["total"] == 1
        assert client.get("/api/v1/incidents?status=ANALYZED").json()["total"] == 1
        assert client.get("/api/v1/incidents?active_only=true").json()["total"] == 2
        assert (
            client.get("/api/v1/incidents?source=DOCKER").json()["items"][0]["incident_id"]
            == "INC-LIST-01"
        )
        assert (
            client.get("/api/v1/incidents?component=postgres").json()["items"][0]["incident_id"]
            == "INC-LIST-02"
        )
        wild = client.get("/api/v1/incidents?q=100%25").json()
        assert wild["total"] == 1 and wild["items"][0]["incident_id"] == "INC-LIST-02"

        # Time range filtering & validation
        tr = client.get(
            "/api/v1/incidents",
            params={
                "since": (t0 + datetime.timedelta(hours=2)).isoformat(),
                "until": (t0 + datetime.timedelta(hours=4)).isoformat(),
            },
        )
        assert tr.status_code == 200
        assert [i["incident_id"] for i in tr.json()["items"]] == ["INC-LIST-02"]

        bad_range = client.get(
            "/api/v1/incidents",
            params={
                "since": (t0 + datetime.timedelta(hours=5)).isoformat(),
                "until": t0.isoformat(),
            },
        )
        assert bad_range.status_code == 422
        assert bad_range.json()["error"]["code"] == "VALIDATION_ERROR"

        # Stable severity sorting ascending vs descending
        sev_desc = client.get("/api/v1/incidents?sort_by=severity&sort_order=desc").json()
        assert [i["incident_id"] for i in sev_desc["items"]] == [
            "INC-LIST-01",
            "INC-LIST-02",
            "INC-LIST-03",
        ]

        # Invalid pagination bounds & query parameters
        assert client.get("/api/v1/incidents?limit=0").status_code == 422
        assert client.get("/api/v1/incidents?limit=101").status_code == 422
        assert client.get("/api/v1/incidents?offset=-1").status_code == 422
        assert client.get("/api/v1/incidents?severity=BOGUS").status_code == 422


def test_incident_details_and_evidence_redaction_and_pagination(tmp_path):
    """Cover detail/evidence happy paths, missing/malformed IDs, redaction, and read-only safety."""
    settings = _api_settings(tmp_path)
    _seed_incident(settings, incident_id="INC-DET-01", with_evidence=True, with_rca=True)
    _seed_incident(settings, incident_id="INC-NO-EV", with_evidence=False, with_rca=False)
    app = create_app(settings)

    with TestClient(app) as client:
        _create_user_and_login(app, client, "viewer2", "ViewerPass!1234", role="viewer")

        # Details + redaction
        det = client.get("/api/v1/incidents/INC-DET-01")
        assert det.status_code == 200
        det_json = det.json()
        assert det_json["incident_id"] == "INC-DET-01"
        assert det_json["version"] == 1
        assert det_json["correlation"]["cascading_failure"] is True
        assert det_json["related_incidents"] == ["INC-20261206-0000"]
        assert "EVID-LOG-01" in det_json["evidence_refs"]
        raw_det = det.text
        assert "rca-tok-1" not in raw_det
        assert "do-not-expose" not in raw_det
        assert "/var/lib/secrets/private.key" not in raw_det
        assert "internal_fs_path" not in raw_det

        # Read-only GET must not bump version
        det_again = client.get("/api/v1/incidents/INC-DET-01")
        assert det_again.json()["version"] == 1

        # Evidence pagination, bounding, and secret scrubbing
        ev_p1 = client.get("/api/v1/incidents/INC-DET-01/evidence?limit=1&offset=0")
        assert ev_p1.status_code == 200
        ev1 = ev_p1.json()
        assert ev1["has_evidence"] is True
        assert ev1["total"] == 2
        assert len(ev1["catalog_entries"]) == 1
        raw_ev = ev_p1.text
        for leaked in (
            "pw99",
            "qtok99",
            "AIza",
            "tok-abc-999",
            "secretval",
            "secret-c-key",
            "k8s_tok_1",
        ):
            assert leaked not in raw_ev

        ev_p2 = client.get("/api/v1/incidents/INC-DET-01/evidence?limit=1&offset=1").json()
        assert len(ev_p2["catalog_entries"]) == 1
        assert len(ev_p2["catalog_entries"][0]["summary"]) <= 2020

        # Empty evidence returns 200 cleanly
        empty_ev = client.get("/api/v1/incidents/INC-NO-EV/evidence")
        assert empty_ev.status_code == 200
        assert empty_ev.json()["has_evidence"] is False
        assert empty_ev.json()["total"] == 0

        # Missing / malformed incident IDs
        not_found = client.get("/api/v1/incidents/INC-DOES-NOT-EXIST")
        assert not_found.status_code == 404
        assert not_found.json()["error"]["code"] == "INCIDENT_NOT_FOUND"
        assert client.get("/api/v1/incidents/INC-DOES-NOT-EXIST/evidence").status_code == 404

        malformed = client.get("/api/v1/incidents/bad..id")
        assert malformed.status_code == 422
        assert malformed.json()["error"]["code"] == "VALIDATION_ERROR"


def test_incident_lifecycle_rbac_csrf_concurrency_and_sqlite_migrations(tmp_path):
    """Cover RBAC, CSRF, acknowledge/PATCH/resolve idempotency, state validation, races, and v1->v2 DB."""
    # 1. Verify v1 -> v2 backward-compatible SQLite migration preserves existing v1 data
    db_path = tmp_path / "dashboard.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL);"
    )
    conn.execute(
        "INSERT INTO schema_migrations VALUES (1, 'v001_initial_dashboard_schema', '2026-01-01T00:00:00Z');"
    )
    conn.execute(
        "CREATE TABLE users (id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, "
        "role TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 1, token_version INTEGER NOT NULL DEFAULT 1, "
        "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, last_login_at TEXT);"
    )
    conn.execute(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, user_id TEXT NOT NULL, token_hash TEXT UNIQUE NOT NULL, "
        "csrf_token TEXT NOT NULL, token_version INTEGER NOT NULL, expires_at TEXT NOT NULL, "
        "revoked_at TEXT, created_at TEXT NOT NULL, user_agent TEXT, client_ip TEXT);"
    )
    conn.execute(
        "CREATE TABLE jobs (id TEXT PRIMARY KEY, job_type TEXT NOT NULL, status TEXT NOT NULL, "
        "cancel_requested INTEGER NOT NULL DEFAULT 0, timeout_seconds REAL NOT NULL, queue_deadline_at TEXT, "
        "deadline_at TEXT, created_by TEXT NOT NULL, payload_json TEXT NOT NULL, result_json TEXT, "
        "error_message TEXT, progress INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT);"
    )
    conn.execute(
        "CREATE TABLE finops_snapshots (id TEXT PRIMARY KEY, created_by TEXT NOT NULL, source_type TEXT NOT NULL, is_synthetic INTEGER NOT NULL, currency TEXT NOT NULL, summary_json TEXT NOT NULL, created_at TEXT NOT NULL);"
    )
    conn.execute(
        "CREATE TABLE dashboard_settings (key TEXT PRIMARY KEY, value_json TEXT NOT NULL, updated_by TEXT, updated_at TEXT NOT NULL);"
    )
    conn.execute(
        "CREATE TABLE audit_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, actor_user_id TEXT, actor_username TEXT, action TEXT NOT NULL, resource_type TEXT, resource_id TEXT, outcome TEXT NOT NULL, detail TEXT, client_ip TEXT, created_at TEXT NOT NULL);"
    )
    conn.execute(
        "INSERT INTO dashboard_settings VALUES ('theme', '{\"mode\":\"dark\"}', 'seed', '2026-01-01T00:00:00Z');"
    )
    conn.execute(
        "INSERT INTO audit_logs (actor_user_id, actor_username, action, outcome, created_at) "
        "VALUES ('u-seed', 'seedadmin', 'system_init', 'success', '2026-01-01T00:00:00Z');"
    )
    conn.commit()
    conn.close()

    settings = _api_settings(tmp_path)
    _seed_incident(settings, incident_id="INC-LIFE-01", status=IncidentStatus.DETECTED)
    _seed_incident(settings, incident_id="INC-LIFE-02", status=IncidentStatus.DETECTED)
    app = create_app(settings)

    with (
        TestClient(app) as anon_client,
        TestClient(app) as viewer_client,
        TestClient(app) as op_client,
        TestClient(app) as admin_client,
    ):
        assert app.state.container.db.schema_version() == LATEST_SCHEMA_VERSION
        # Verify pre-existing v1 rows survived v1 -> v2 upgrade intact
        assert (
            app.state.container.db.read(
                lambda c: c.execute(
                    "SELECT value_json FROM dashboard_settings WHERE key = 'theme';"
                ).fetchone()["value_json"]
            )
            == '{"mode":"dark"}'
        )
        assert (
            app.state.container.db.read(
                lambda c: c.execute(
                    "SELECT COUNT(*) AS cnt FROM audit_logs WHERE action = 'system_init';"
                ).fetchone()["cnt"]
            )
            == 1
        )

        # Unauthenticated requests rejected with 401
        assert anon_client.get("/api/v1/incidents").status_code == 401
        assert (
            anon_client.post(
                "/api/v1/incidents/INC-LIFE-01/acknowledge", headers=TRUSTED_HEADERS
            ).status_code
            == 401
        )
        assert (
            anon_client.patch(
                "/api/v1/incidents/INC-LIFE-01",
                json={"status": "INVESTIGATING"},
                headers=TRUSTED_HEADERS,
            ).status_code
            == 401
        )

        # Viewer denied write operations with 403
        viewer_hdrs = _create_user_and_login(
            app, viewer_client, "viewer_rbac", "ViewerPass!1234", role="viewer"
        )
        assert (
            viewer_client.post(
                "/api/v1/incidents/INC-LIFE-01/acknowledge", headers=viewer_hdrs
            ).status_code
            == 403
        )
        assert (
            viewer_client.patch(
                "/api/v1/incidents/INC-LIFE-01",
                json={"status": "INVESTIGATING"},
                headers=viewer_hdrs,
            ).status_code
            == 403
        )
        assert (
            viewer_client.post(
                "/api/v1/incidents/INC-LIFE-01/resolve", headers=viewer_hdrs
            ).status_code
            == 403
        )

        # Operator CSRF checks
        op_hdrs = _create_user_and_login(
            app, op_client, "op_user", "OperatorPass!1234", role="operator"
        )
        assert (
            op_client.post(
                "/api/v1/incidents/INC-LIFE-01/acknowledge",
                headers={**TRUSTED_HEADERS, "X-CSRF-Token": "wrong-csrf"},
            ).status_code
            == 403
        )
        assert (
            op_client.post(
                "/api/v1/incidents/INC-LIFE-01/acknowledge",
                headers={"Origin": "https://evil.example", "X-CSRF-Token": op_hdrs["X-CSRF-Token"]},
            ).status_code
            == 403
        )

        # Acknowledge + idempotency
        ack1 = op_client.post(
            "/api/v1/incidents/INC-LIFE-01/acknowledge",
            json={"note": "On-call engineer investigating"},
            headers=op_hdrs,
        )
        assert ack1.status_code == 200
        ack1_body = ack1.json()
        assert ack1_body["acknowledged_by"] == "op_user"
        assert ack1_body["acknowledged_at"] is not None
        assert ack1_body["version"] == 2
        assert len(ack1_body["status_history"]) == 1

        ack2 = op_client.post("/api/v1/incidents/INC-LIFE-01/acknowledge", headers=op_hdrs)
        assert ack2.status_code == 200
        assert ack2.json()["version"] == 2  # idempotent: no duplicate mutation

        # Schema rejects arbitrary / non-lifecycle fields (extra="forbid")
        assert (
            op_client.patch(
                "/api/v1/incidents/INC-LIFE-01",
                json={"status": "INVESTIGATING", "severity": "INFO"},
                headers=op_hdrs,
            ).status_code
            == 422
        )
        assert (
            op_client.patch(
                "/api/v1/incidents/INC-LIFE-01",
                json={"status": "INVALID_STATE"},
                headers=op_hdrs,
            ).status_code
            == 422
        )

        # Admin status transitions + resolve + invalid transitions
        admin_hdrs = _create_user_and_login(
            app, admin_client, "adminuser", "AdminPass!12345", role="admin"
        )
        patch_inv = admin_client.patch(
            "/api/v1/incidents/INC-LIFE-01",
            json={
                "status": "INVESTIGATING",
                "note": "Checking node pressure",
                "expected_version": 2,
            },
            headers=admin_hdrs,
        )
        assert patch_inv.status_code == 200
        assert patch_inv.json()["status"] == "INVESTIGATING"
        assert patch_inv.json()["version"] == 3

        # Stale expected_version returns 409 CONCURRENCY_CONFLICT
        stale = admin_client.patch(
            "/api/v1/incidents/INC-LIFE-01",
            json={"status": "ANALYZED", "expected_version": 2},
            headers=admin_hdrs,
        )
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "CONCURRENCY_CONFLICT"

        # Resolve (by operator) + idempotent repeated resolve (by admin)
        res1 = op_client.post(
            "/api/v1/incidents/INC-LIFE-01/resolve",
            json={"resolution_summary": "Scaled replica pool and cleared backlog"},
            headers=op_hdrs,
        )
        assert res1.status_code == 200
        assert res1.json()["status"] == "RESOLVED"
        assert res1.json()["resolved_by"] == "op_user"
        assert "Scaled replica pool" in res1.json()["resolution_notes"]

        res2 = admin_client.post("/api/v1/incidents/INC-LIFE-01/resolve", headers=admin_hdrs)
        assert res2.status_code == 200
        assert res2.json()["resolved_by"] == "op_user"
        assert res2.json()["version"] == res1.json()["version"]

        # Disallowed transition RESOLVED -> DETECTED (400), CLOSED blocks further lifecycle edits (409)
        bad_trans = admin_client.patch(
            "/api/v1/incidents/INC-LIFE-01",
            json={"status": "DETECTED"},
            headers=admin_hdrs,
        )
        assert bad_trans.status_code == 400
        assert bad_trans.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

        closed = admin_client.patch(
            "/api/v1/incidents/INC-LIFE-01",
            json={"status": "CLOSED", "note": "Verified stable"},
            headers=admin_hdrs,
        )
        assert closed.status_code == 200
        closed_body = closed.json()
        assert closed_body["status"] == "CLOSED"
        assert closed_body["closed_by"] == "adminuser"
        assert closed.headers.get("cache-control") == "no-store"

        # CLOSED rejects CLOSED -> CLOSED and any further edits with 409
        closed_again = admin_client.patch(
            "/api/v1/incidents/INC-LIFE-01",
            json={"status": "CLOSED"},
            headers=admin_hdrs,
        )
        assert closed_again.status_code == 409
        assert closed_again.json()["error"]["code"] == "CONCURRENCY_CONFLICT"
        assert closed_again.headers.get("cache-control") == "no-store"

        # Same-status PATCH with note rejects instead of silently dropping operator notes
        noop_with_note = admin_client.patch(
            "/api/v1/incidents/INC-LIFE-02",
            json={"status": "DETECTED", "note": "Should not be dropped"},
            headers=admin_hdrs,
        )
        assert noop_with_note.status_code == 400
        assert noop_with_note.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

        assert (
            admin_client.post(
                "/api/v1/incidents/INC-LIFE-01/resolve", headers=admin_hdrs
            ).status_code
            == 409
        )
        assert (
            admin_client.patch(
                "/api/v1/incidents/INC-LIFE-01",
                json={"status": "INVESTIGATING"},
                headers=admin_hdrs,
            ).status_code
            == 409
        )

        # Concurrent lifecycle updates on INC-LIFE-02 with expected_version=1 -> one 200, others 409
        def _race_update():
            with TestClient(app) as rc:
                hdrs = _create_user_and_login(app, rc, "adminuser", "AdminPass!12345", role="admin")
                return rc.patch(
                    "/api/v1/incidents/INC-LIFE-02",
                    json={"status": "INVESTIGATING", "expected_version": 1},
                    headers=hdrs,
                ).status_code

        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(_race_update) for _ in range(4)]
            results = [f.result(timeout=10.0) for f in futs]
        assert results.count(200) == 1
        assert results.count(409) == 3

        # OpenAPI documents all Stage 9.5.2 endpoints and audit_logs captures lifecycle events
        openapi = admin_client.get("/api/v1/openapi.json").json()["paths"]
        assert "/api/v1/incidents" in openapi
        assert "/api/v1/incidents/{incident_id}" in openapi
        assert "/api/v1/incidents/{incident_id}/evidence" in openapi
        assert "/api/v1/incidents/{incident_id}/acknowledge" in openapi
        assert "/api/v1/incidents/{incident_id}/resolve" in openapi

        audit_resp = admin_client.get("/api/v1/auth/audit?limit=50")
        assert audit_resp.status_code == 200
        actions = [entry["action"] for entry in audit_resp.json()["items"]]
        assert "incident_acknowledge" in actions
        assert "incident_status_update" in actions
        assert "incident_resolve" in actions

        # SQLite transaction rollback leaves zero partial incident or status history rows on failure
        idx_repo = app.state.container.incident_index
        before_hist = len(idx_repo.get_history("INC-LIFE-02"))
        try:

            def _failing_tx(conn):
                conn.execute(
                    "INSERT INTO incident_status_history "
                    "(incident_id, from_status, to_status, action, actor_username, changed_at) "
                    "VALUES ('INC-LIFE-02', 'INVESTIGATING', 'RESOLVED', 'resolve', 'op_user', '2026-12-06T00:00:00Z');"
                )
                raise RuntimeError("Simulated mid-transaction failure")

            app.state.container.db.write(_failing_tx)
        except RuntimeError:
            pass
        assert len(idx_repo.get_history("INC-LIFE-02")) == before_hist


def test_sync_snapshot_monotonic_version_and_non_finite_and_error_redaction(tmp_path):
    """Regression coverage for stale snapshot monotonicity, NaN metrics, and path/PID redaction."""
    app = create_app(_api_settings(tmp_path))
    repo = IncidentRepository(storage_dir=tmp_path / "incidents")
    now = datetime.datetime.now(datetime.timezone.utc)
    repo.save(
        Incident(
            incident_id="INC-REG-01",
            title="Regression check incident",
            severity=Severity.HIGH,
            category=Category.INFRASTRUCTURE,
            status=IncidentStatus.DETECTED,
            components_affected=["api-gw"],
            created_at=now,
            updated_at=now,
            evidence=CorrelatedEvidence(
                metric_anomalies={
                    "cpu_pct": 91.5,
                    "bad_nan": float("nan"),
                    "bad_inf": float("inf"),
                }
            ),
        )
    )

    with TestClient(app) as client:
        hdrs = _create_user_and_login(app, client, "adminuser", "AdminPass!12345", role="admin")

        # 1. Non-finite metric anomalies are filtered cleanly before JSON encoding
        ev_res = client.get("/api/v1/incidents/INC-REG-01/evidence")
        assert ev_res.status_code == 200
        assert ev_res.json()["metric_anomalies"] == {"cpu_pct": 91.5}

        # 2. Stale sync_snapshot record with lower version never overwrites newer resolved state
        resolve_res = client.post(
            "/api/v1/incidents/INC-REG-01/resolve",
            json={"resolution_summary": "Recovered gateway"},
            headers=hdrs,
        )
        assert resolve_res.status_code == 200
        svc = app.state.container.incident_service
        current_inc = svc.incident_repo.get_or_raise("INC-REG-01")
        assert current_inc.version == 2

        stale_rec = svc._to_index_record(current_inc)
        stale_rec["version"] = 1
        stale_rec["status"] = "DETECTED"
        stale_rec["resolved_by"] = None
        svc.index_repo.sync_snapshot([stale_rec], synced_at="2026-12-06T00:00:00Z")

        row = svc.index_repo.get_incident("INC-REG-01")
        assert row is not None
        assert row["version"] == 2
        assert row["status"] == "RESOLVED"
        assert row["resolved_by"] == "adminuser"

        # 3. RepositoryLockError (503) and IncidentError (500) do not leak host paths or PIDs
        with patch.object(
            svc,
            "list_incidents",
            side_effect=RepositoryLockError(
                "Lock timeout on /var/lib/devops/.incidents.lock held by prod-node-1 pid=4242"
            ),
        ):
            lock_res = client.get("/api/v1/incidents")
        assert lock_res.status_code == 503
        assert lock_res.json()["error"]["code"] == "REPOSITORY_LOCK_ERROR"
        assert "/var/lib/devops" not in lock_res.text
        assert "pid=4242" not in lock_res.text
        assert "prod-node-1" not in lock_res.text

        with patch.object(
            svc,
            "list_incidents",
            side_effect=IncidentError(
                "Corrupt JSON file C:\\secrets\\incidents.json on host internal-host-02"
            ),
        ):
            err_res = client.get("/api/v1/incidents")
        assert err_res.status_code == 500
        assert err_res.json()["error"]["code"] == "INCIDENT_ERROR"
        assert "incidents.json" not in err_res.text
        assert "internal-host-02" not in err_res.text


def test_reopen_clears_ack_and_resolution_notes_and_concurrent_resolve_no_version(tmp_path):
    """Reopening RESOLVED -> INVESTIGATING resets ack/resolution state; concurrent resolve stays 200."""
    settings = _api_settings(tmp_path)
    _seed_incident(settings, incident_id="INC-REOPEN-01", status=IncidentStatus.DETECTED)
    _seed_incident(settings, incident_id="INC-CONC-01", status=IncidentStatus.DETECTED)
    app = create_app(settings)

    with TestClient(app) as op_client, TestClient(app) as admin_client:
        op_hdrs = _create_user_and_login(
            app, op_client, "op_reopen", "OperatorPass!123", "operator"
        )
        admin_hdrs = _create_user_and_login(
            app, admin_client, "admin_reopen", "AdminPass!12345", "admin"
        )

        ack = op_client.post("/api/v1/incidents/INC-REOPEN-01/acknowledge", headers=op_hdrs)
        assert ack.status_code == 200 and ack.json()["acknowledged_by"] == "op_reopen"

        res = op_client.post(
            "/api/v1/incidents/INC-REOPEN-01/resolve",
            json={"resolution_summary": "Initial fix applied"},
            headers=op_hdrs,
        )
        assert res.status_code == 200 and res.json()["resolved_by"] == "op_reopen"

        reopen = admin_client.patch(
            "/api/v1/incidents/INC-REOPEN-01",
            json={"status": "INVESTIGATING", "note": "Errors returned after deploy"},
            headers=admin_hdrs,
        )
        assert reopen.status_code == 200
        rbody = reopen.json()
        assert rbody["status"] == "INVESTIGATING"
        assert rbody["resolved_at"] is None
        assert rbody["resolved_by"] is None
        assert rbody["resolution_notes"] is None
        assert rbody["acknowledged_by"] is None
        assert rbody["acknowledged_at"] is None

        reack = admin_client.post("/api/v1/incidents/INC-REOPEN-01/acknowledge", headers=admin_hdrs)
        assert reack.status_code == 200
        assert reack.json()["acknowledged_by"] == "admin_reopen"
        assert len(reack.json()["status_history"]) == 4

        # Concurrent resolve without expected_version -> single transition + idempotent 200s
        def _race_resolve():
            with TestClient(app) as rc:
                hdrs = _create_user_and_login(
                    app, rc, "admin_reopen", "AdminPass!12345", role="admin"
                )
                return rc.post(
                    "/api/v1/incidents/INC-CONC-01/resolve",
                    json={"resolution_summary": "Concurrent fix"},
                    headers=hdrs,
                ).status_code

        with ThreadPoolExecutor(max_workers=4) as pool:
            statuses = [
                f.result(timeout=10.0) for f in [pool.submit(_race_resolve) for _ in range(4)]
            ]
        assert statuses == [200, 200, 200, 200]
        final_conc = admin_client.get("/api/v1/incidents/INC-CONC-01").json()
        assert final_conc["version"] == 2
        assert len(final_conc["status_history"]) == 1


def test_large_repo_malformed_record_external_sync_and_atomic_audit_rollback(tmp_path):
    """Ensure >1000 incidents & malformed siblings are never pruned and external/partial writes heal."""
    settings = _api_settings(tmp_path)
    repo = IncidentRepository(storage_dir=settings.incident_storage_dir)
    base_ts = datetime.datetime(2026, 12, 1, 0, 0, 0, tzinfo=datetime.timezone.utc)
    bulk_data: dict[str, dict] = {}
    for i in range(1005):
        inc_id = f"INC-BULK-{i:04d}"
        ts = base_ts + datetime.timedelta(seconds=i)
        inc = Incident(
            incident_id=inc_id,
            version=1,
            title=f"Bulk incident {i}",
            category=Category.INFRASTRUCTURE,
            severity=Severity.LOW,
            status=IncidentStatus.DETECTED,
            created_at=ts,
            updated_at=ts,
        )
        bulk_data[inc_id] = inc.model_dump(mode="json")
    repo.primary_file.parent.mkdir(parents=True, exist_ok=True)
    repo.primary_file.write_text(json.dumps(bulk_data), encoding="utf-8")

    app = create_app(settings)
    with TestClient(app, raise_server_exceptions=False) as client:
        hdrs = _create_user_and_login(app, client, "admin_bulk", "AdminPass!12345", role="admin")

        # Oldest record (outside top-1000 window) is acknowledged & retained across full sync + malformed sibling
        ack_old = client.post("/api/v1/incidents/INC-BULK-0000/acknowledge", headers=hdrs)
        assert ack_old.status_code == 200
        assert ack_old.json()["acknowledged_by"] == "admin_bulk"

        disk = json.loads(repo.primary_file.read_text(encoding="utf-8"))
        disk["INC-MALFORMED-99"] = {"incident_id": "INC-MALFORMED-99", "severity": "INVALID_ENUM"}
        repo.primary_file.write_text(json.dumps(disk), encoding="utf-8")

        listing = client.get("/api/v1/incidents?sort_by=created_at&sort_order=asc&limit=10")
        assert listing.status_code == 200
        assert listing.json()["total"] == 1005
        assert listing.json()["items"][0]["incident_id"] == "INC-BULK-0000"
        assert listing.json()["items"][0]["acknowledged_by"] == "admin_bulk"

        det_old = client.get("/api/v1/incidents/INC-BULK-0000").json()
        assert len(det_old["status_history"]) == 1

        # External write immediately after API write is immediately visible on next GET
        _seed_incident(settings, incident_id="INC-EXT-AFTER-WRITE", title="External CLI incident")
        ext_list = client.get("/api/v1/incidents?q=INC-EXT-AFTER-WRITE")
        assert ext_list.status_code == 200
        assert ext_list.json()["total"] == 1

        # Simulated SQLite failure inside upsert_with_history rolls back audit_logs and recovers _lifecycle
        svc = app.state.container.incident_service
        with patch.object(
            svc.index_repo, "upsert_with_history", side_effect=RuntimeError("SQLITE_IO")
        ):
            res_fail = client.post("/api/v1/incidents/INC-BULK-0001/resolve", headers=hdrs)
        assert res_fail.status_code == 500
        # Next read self-heals SQLite index including resolved_by recovered from _lifecycle metadata
        healed = client.get("/api/v1/incidents/INC-BULK-0001").json()
        assert healed["status"] == "RESOLVED"
        assert healed["resolved_by"] == "admin_bulk"

        # Simulated SQLite failure during audit insert rolls back incidents and status_history atomically
        pre_row = svc.index_repo.get_incident("INC-BULK-0002")
        pre_hist = len(svc.index_repo.get_history("INC-BULK-0002"))
        rec2 = dict(pre_row)
        rec2["version"] = int(pre_row["version"]) + 1
        rec2["status"] = "INVESTIGATING"
        try:
            svc.index_repo.upsert_with_history(
                rec2,
                synced_at="2026-12-06T00:00:00Z",
                history_entry={
                    "from_status": "DETECTED",
                    "to_status": "INVESTIGATING",
                    "action": "status_update",
                    "actor_user_id": "u1",
                    "actor_username": "admin_bulk",
                    "note": "tx test",
                    "request_id": "req-tx",
                    "changed_at": "2026-12-06T00:00:00Z",
                },
                audit_entry={"action": None},  # violates NOT NULL in audit_logs
            )
        except sqlite3.IntegrityError:
            pass
        assert svc.index_repo.get_incident("INC-BULK-0002")["status"] == "DETECTED"
        assert len(svc.index_repo.get_history("INC-BULK-0002")) == pre_hist


def test_nested_evidence_sanitization_and_real_file_io_error_isolation(tmp_path):
    """Cover NaN/Inf in nested raw dicts, key scrubbing, and non-leaking FILE_WRITE_ERROR."""
    settings = _api_settings(tmp_path)
    syn_tok = "".join(["ghp_", "UnitTestToken1234567890123456789012"])
    repo = IncidentRepository(storage_dir=settings.incident_storage_dir)
    now = datetime.datetime.now(datetime.timezone.utc)
    nested_deep: dict = {"leaf": "ok"}
    for _ in range(10):
        nested_deep = {"child": nested_deep}

    repo.save(
        Incident(
            incident_id="INC-DEEP-01",
            title="Nested payload safety",
            category=Category.CONTAINER,
            severity=Severity.HIGH,
            status=IncidentStatus.DETECTED,
            components_affected=["api-gw"],
            created_at=now,
            updated_at=now,
            evidence=CorrelatedEvidence(
                container_states=[
                    {
                        f"https://u:p@reg.local/img?token={syn_tok}": float("nan"),
                        "cpu_inf": float("inf"),
                        "huge": "Z" * 3500,
                        "deep": nested_deep,
                    }
                ],
                k8s_events=[{"neg_inf": float("-inf")}],
                probe_failures=[{"latency": float("nan")}],
            ),
            metadata={"root_cause_precedence": {"score": float("nan")}},
        )
    )

    app = create_app(settings)
    with TestClient(app) as client:
        hdrs = _create_user_and_login(app, client, "admin_io", "AdminPass!12345", role="admin")

        ev_res = client.get("/api/v1/incidents/INC-DEEP-01/evidence")
        assert ev_res.status_code == 200
        assert syn_tok not in ev_res.text
        assert "u:p@" not in ev_res.text
        c_state = ev_res.json()["container_states"][0]
        assert c_state["cpu_inf"] is None
        assert len(c_state["huge"]) <= 2020

        det_res = client.get("/api/v1/incidents/INC-DEEP-01")
        assert det_res.status_code == 200
        assert det_res.json()["correlation"]["root_cause_precedence"]["score"] is None

        # Unwrapped FILE_WRITE_ERROR from storage does not expose host filesystem paths
        with patch(
            "devops_ai.incident.repository.atomic_write_text",
            side_effect=DevOpsAIError(
                "Failed to write destination file 'C:\\sensitive\\host\\incidents.json': disk full",
                code="FILE_WRITE_ERROR",
            ),
        ):
            io_res = client.post("/api/v1/incidents/INC-DEEP-01/acknowledge", headers=hdrs)
        assert io_res.status_code == 500
        assert io_res.json()["error"]["code"] == "FILE_WRITE_ERROR"
        assert "C:\\sensitive" not in io_res.text
        assert "incidents.json" not in io_res.text
