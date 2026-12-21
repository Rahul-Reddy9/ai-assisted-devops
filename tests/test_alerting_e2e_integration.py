# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Isolated E2E alerting contract and lifecycle integration tests."""

from pathlib import Path
import json
import shutil
import subprocess
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
ALERTS_FILE = REPO_ROOT / "prometheus" / "alerts.yml"
ALERTS_TEST_FILE = REPO_ROOT / "prometheus" / "alerts.test.yml"
ALERTMANAGER_FILE = REPO_ROOT / "alertmanager" / "alertmanager.yml"
PROM_STANDALONE = REPO_ROOT / "prometheus" / "prometheus.yml"
PROM_FULLSTACK = REPO_ROOT / "prometheus" / "prometheus.fullstack.yml"
GRAFANA_ALERTING_DASHBOARD = (
    REPO_ROOT / "grafana" / "dashboards" / "devops_ai_alerting_and_api.json"
)


def _load_yaml(path: Path) -> dict:
    assert path.is_file(), f"Required file missing: {path}"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"Expected YAML mapping in {path}"
    return data


def test_prometheus_rules_align_with_alertmanager_routing_and_inhibition() -> None:
    """Verify every Prometheus alert severity and label aligns with Alertmanager routes."""
    alerts_data = _load_yaml(ALERTS_FILE)
    am_data = _load_yaml(ALERTMANAGER_FILE)

    rules = {
        rule["alert"]: rule
        for group in alerts_data.get("groups", [])
        for rule in group.get("rules", [])
    }
    assert set(rules.keys()) == {
        "DevOpsAITargetDown",
        "DevOpsAIAPITargetDown",
        "PrometheusTargetDown",
        "DevOpsAIHighSystemCPU",
        "DevOpsAIAPIHigh5xxRate",
        "DevOpsAITLSCertificateExpiringSoon",
        "DevOpsAITLSCertificateExpiryCritical",
        "DevOpsAITLSCertificateProbeFailed",
    }

    route = am_data["route"]
    sub_routes = {r["receiver"]: r for r in route.get("routes", [])}
    assert "internal-critical" in sub_routes
    assert "internal-warning" in sub_routes

    # Verify every rule's severity maps to an explicit internal receiver
    for name, rule in rules.items():
        sev = rule.get("labels", {}).get("severity")
        assert sev in {"critical", "warning"}, f"Unexpected severity on {name}: {sev}"
        expected_receiver = f"internal-{sev}"
        matchers = sub_routes[expected_receiver].get("matchers", [])
        assert any(sev in m for m in matchers), (
            f"Receiver {expected_receiver} does not match severity={sev}"
        )

    # Verify inhibition rule targets actual alert names
    inhibit = am_data.get("inhibit_rules", [])
    assert len(inhibit) >= 1
    assert any(
        'alertname = "DevOpsAITargetDown"' in r.get("source_matchers", [])
        and 'alertname = "DevOpsAIHighSystemCPU"' in r.get("target_matchers", [])
        and "instance" in r.get("equal", [])
        for r in inhibit
    )


def test_standalone_and_fullstack_alerting_independence() -> None:
    """Verify standalone and full-stack Prometheus configs share Alertmanager without coupling."""
    standalone = _load_yaml(PROM_STANDALONE)
    fullstack = _load_yaml(PROM_FULLSTACK)

    for cfg in (standalone, fullstack):
        assert "/etc/prometheus/alerts.yml" in cfg.get("rule_files", [])
        targets = [
            t
            for am in cfg.get("alerting", {}).get("alertmanagers", [])
            for sc in am.get("static_configs", [])
            for t in sc.get("targets", [])
        ]
        assert "alertmanager:9093" in targets

    standalone_jobs = {j["job_name"] for j in standalone.get("scrape_configs", [])}
    fullstack_jobs = {j["job_name"] for j in fullstack.get("scrape_configs", [])}
    assert standalone_jobs == {"devops-ai", "prometheus"}
    assert fullstack_jobs == {"devops-ai", "prometheus", "devops-ai-api"}


def test_lifecycle_unit_tests_cover_all_transitions() -> None:
    """Verify alerts.test.yml exercises inactive, firing, and resolved states."""
    lifecycle = _load_yaml(ALERTS_TEST_FILE)
    assert "alerts.yml" in lifecycle.get("rule_files", [])
    tests = lifecycle.get("tests", [])

    firing_seen: set[str] = set()
    inactive_seen: set[str] = set()
    for group in tests:
        for case in group.get("alert_rule_test", []):
            name = case["alertname"]
            if case.get("exp_alerts"):
                firing_seen.add(name)
            else:
                inactive_seen.add(name)

    expected = {
        "DevOpsAITargetDown",
        "DevOpsAIAPITargetDown",
        "PrometheusTargetDown",
        "DevOpsAIHighSystemCPU",
        "DevOpsAIAPIHigh5xxRate",
        "DevOpsAITLSCertificateExpiringSoon",
        "DevOpsAITLSCertificateExpiryCritical",
        "DevOpsAITLSCertificateProbeFailed",
    }
    assert firing_seen == expected
    assert inactive_seen == expected


def test_promtool_and_amtool_when_available() -> None:
    """Run native promtool/amtool checks if installed on PATH (Docker path tested separately)."""
    promtool = shutil.which("promtool")
    if promtool:
        res = subprocess.run(
            [promtool, "test", "rules", str(ALERTS_TEST_FILE)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, res.stdout + res.stderr

    amtool = shutil.which("amtool")
    if amtool:
        res = subprocess.run(
            [amtool, "check-config", str(ALERTMANAGER_FILE)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, res.stdout + res.stderr


def test_grafana_alerting_dashboard_schema_and_metrics() -> None:
    """Verify the provisioned API & Alerting Grafana dashboard uses valid existing metrics."""
    assert GRAFANA_ALERTING_DASHBOARD.is_file(), f"Missing {GRAFANA_ALERTING_DASHBOARD}"
    dash = json.loads(GRAFANA_ALERTING_DASHBOARD.read_text(encoding="utf-8"))
    assert dash.get("uid") == "devops-ai-alerting-api"
    panels = dash.get("panels", [])
    assert len(panels) >= 12

    exprs: list[str] = []
    for panel in panels:
        if panel.get("type") == "row":
            continue
        assert panel.get("datasource", {}).get("uid") == "Prometheus"
        for target in panel.get("targets", []):
            expr = str(target.get("expr", "")).strip()
            assert expr
            exprs.append(expr)

    joined = "\n".join(exprs)
    for expected_metric in (
        'up{job="devops-ai"}',
        'up{job="prometheus"}',
        'up{job="devops-ai-api"}',
        "prometheus_notifications_alertmanagers_discovered",
        "prometheus_notifications_errors_total",
        "ALERTS",
        "devops_ai_api_http_requests_total",
        "devops_ai_api_http_request_duration_seconds_bucket",
        "devops_ai_system_cpu_usage_percent",
    ):
        assert expected_metric in joined, f"Missing metric {expected_metric} in dashboard"
