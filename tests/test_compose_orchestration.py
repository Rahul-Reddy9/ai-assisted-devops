# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Tests for Docker Compose monitoring orchestration and Prometheus/Grafana provisioning."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"
FULLSTACK_COMPOSE_FILE = REPO_ROOT / "docker-compose.fullstack.yml"
BRIDGE_COMPOSE_FILE = REPO_ROOT / "docker-compose.monitoring-bridge.yml"
TLS_COMPOSE_FILE = REPO_ROOT / "docker-compose.tls.yml"
CADDYFILE_PATH = REPO_ROOT / "caddy" / "Caddyfile"
NGINX_CONF_PATH = REPO_ROOT / "frontend" / "nginx.conf"
PROMETHEUS_CONFIG = REPO_ROOT / "prometheus" / "prometheus.yml"
PROMETHEUS_FULLSTACK_CONFIG = REPO_ROOT / "prometheus" / "prometheus.fullstack.yml"
PROMETHEUS_ALERTS = REPO_ROOT / "prometheus" / "alerts.yml"
PROMETHEUS_ALERTS_TEST = REPO_ROOT / "prometheus" / "alerts.test.yml"
ALERTMANAGER_CONFIG = REPO_ROOT / "alertmanager" / "alertmanager.yml"
GRAFANA_DATASOURCE = REPO_ROOT / "grafana" / "provisioning" / "datasources" / "prometheus.yaml"
GRAFANA_DASHBOARDS_PROV = REPO_ROOT / "grafana" / "provisioning" / "dashboards" / "dashboards.yaml"
GRAFANA_DASHBOARD_JSON = REPO_ROOT / "grafana" / "dashboards" / "devops_ai_overview.json"


@pytest.fixture(scope="module")
def compose_data() -> dict:
    """Parse and return root docker-compose.yml data."""
    assert COMPOSE_FILE.is_file(), f"docker-compose.yml not found at {COMPOSE_FILE}"
    raw = COMPOSE_FILE.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert isinstance(data, dict), "docker-compose.yml must parse to a dictionary"
    return data


@pytest.fixture(scope="module")
def prometheus_data() -> dict:
    """Parse and return prometheus/prometheus.yml data."""
    assert PROMETHEUS_CONFIG.is_file(), f"prometheus.yml not found at {PROMETHEUS_CONFIG}"
    raw = PROMETHEUS_CONFIG.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert isinstance(data, dict), "prometheus.yml must parse to a dictionary"
    return data


def test_compose_file_structure(compose_data: dict):
    """Verify compose file contains required top-level services, networks, and volumes."""
    assert "services" in compose_data, "Compose file must define 'services'"
    services = compose_data["services"]
    assert "devops-ai" in services, "Service 'devops-ai' must be defined"
    assert "prometheus" in services, "Service 'prometheus' must be defined"
    assert "grafana" in services, "Service 'grafana' must be defined"

    assert "networks" in compose_data, "Compose file must define 'networks'"
    assert "volumes" in compose_data, "Compose file must define 'volumes'"
    volumes = compose_data["volumes"]
    assert "prometheus_data" in volumes, "Volume 'prometheus_data' must be defined"
    assert "grafana_data" in volumes, "Volume 'grafana_data' must be defined"


def test_devops_ai_service_configuration(compose_data: dict):
    """Verify devops-ai service build, command, ports, and healthcheck."""
    svc = compose_data["services"]["devops-ai"]

    # Build context
    assert "build" in svc, "devops-ai service must configure 'build'"
    build_cfg = svc["build"]
    assert build_cfg.get("context") == ".", "Build context must be root '.'"
    assert build_cfg.get("dockerfile") == "Dockerfile", "Dockerfile must be root 'Dockerfile'"

    # Command executes metrics serve
    cmd = svc.get("command", [])
    if isinstance(cmd, list):
        cmd_str = " ".join(cmd)
    else:
        cmd_str = str(cmd)
    assert "metrics" in cmd_str, "Command must invoke 'metrics'"
    assert "serve" in cmd_str, "Command must invoke 'serve'"
    assert "9090" in cmd_str, "Metrics server command must bind to port 9090"

    # Port mapping
    ports = [str(p) for p in svc.get("ports", [])]
    assert any("9090:9090" in p or "9090" in p for p in ports), "Must expose port 9090"
    assert any("127.0.0.1" in p or "METRICS_BIND_IP" in p for p in ports), (
        "devops-ai service must default to safe localhost binding (127.0.0.1)"
    )

    # Environment and networking
    env = svc.get("environment", [])
    env_str = str(env)
    assert "LOG_FORMAT=json" in env_str, "devops-ai service must configure LOG_FORMAT=json"
    assert "OLLAMA_HOST" in env_str, "devops-ai service must configure OLLAMA_HOST"
    assert "PROMETHEUS_MULTIPROC_DIR" in env_str, (
        "devops-ai service must configure PROMETHEUS_MULTIPROC_DIR"
    )
    assert "/app/data/metrics_spool" in env_str, (
        "devops-ai service must persist multiprocess spool inside /app/data"
    )
    assert "METRICS_PROBE_INTERVAL_SECONDS" in env_str, (
        "devops-ai service must configure METRICS_PROBE_INTERVAL_SECONDS"
    )

    extra_hosts = svc.get("extra_hosts", [])
    assert any("host.docker.internal:host-gateway" in str(h) for h in extra_hosts), (
        "devops-ai service must configure host.docker.internal in extra_hosts"
    )

    # Health check
    assert "healthcheck" in svc, "devops-ai service must specify healthcheck"
    hc = svc["healthcheck"]
    test_cmd = hc.get("test", [])
    test_str = " ".join(test_cmd) if isinstance(test_cmd, list) else str(test_cmd)
    assert "devops-ai" in test_str and "health" in test_str and "check" in test_str


def test_prometheus_service_configuration(compose_data: dict):
    """Verify prometheus service image, port mapping, and volume mounts."""
    svc = compose_data["services"]["prometheus"]

    # Image
    image = svc.get("image", "")
    assert "prom/prometheus" in image, f"Prometheus must use official image, got: {image}"

    # Port mapping: host 9091 -> container 9090 to avoid conflict with devops-ai 9090
    ports = [str(p) for p in svc.get("ports", [])]
    assert any("9091:9090" in p for p in ports), (
        "Prometheus must map host port 9091 to container 9090 to avoid host collisions"
    )
    assert any("127.0.0.1" in p or "PROMETHEUS_BIND_IP" in p for p in ports), (
        "Prometheus service must default to safe localhost binding (127.0.0.1)"
    )

    # Health check
    assert "healthcheck" in svc, "Prometheus service must specify healthcheck"
    hc = svc["healthcheck"]
    test_cmd = hc.get("test", [])
    test_str = " ".join(test_cmd) if isinstance(test_cmd, list) else str(test_cmd)
    assert "healthy" in test_str or "wget" in test_str, "Prometheus healthcheck must test endpoint"

    # Volumes
    volumes = [str(v) for v in svc.get("volumes", [])]
    assert any("prometheus.yml:/etc/prometheus/prometheus.yml:ro" in v for v in volumes), (
        "Must mount prometheus.yml read-only"
    )
    assert any("prometheus_data:/prometheus" in v for v in volumes), (
        "Must mount persistent prometheus_data volume"
    )

    # Dependency on devops-ai health
    depends = svc.get("depends_on", {})
    if isinstance(depends, dict):
        assert "devops-ai" in depends, "Prometheus must depend on devops-ai"
        assert depends["devops-ai"].get("condition") == "service_healthy"
    elif isinstance(depends, list):
        assert "devops-ai" in depends


def test_grafana_service_configuration(compose_data: dict):
    """Verify grafana service image, port mapping, provisioning volumes, and credentials."""
    svc = compose_data["services"]["grafana"]

    # Image
    image = svc.get("image", "")
    assert "grafana/grafana" in image, f"Grafana must use official image, got: {image}"

    # Port mapping: 3000:3000
    ports = [str(p) for p in svc.get("ports", [])]
    assert any("3000:3000" in p or "3000" in p for p in ports), "Must map port 3000"
    assert any("127.0.0.1" in p or "GRAFANA_BIND_IP" in p for p in ports), (
        "Grafana service must default to safe localhost binding (127.0.0.1)"
    )

    # Health check
    assert "healthcheck" in svc, "Grafana service must specify healthcheck"
    hc = svc["healthcheck"]
    test_cmd = hc.get("test", [])
    test_str = " ".join(test_cmd) if isinstance(test_cmd, list) else str(test_cmd)
    assert "health" in test_str or "wget" in test_str, "Grafana healthcheck must test endpoint"

    # Configurable credentials via environment variables
    env = svc.get("environment", {})
    env_str = str(env)
    assert "GF_SECURITY_ADMIN_USER" in env_str, "Must configure admin user via environment"
    assert "GF_SECURITY_ADMIN_PASSWORD" in env_str, "Must configure admin password via environment"
    # Ensure no hardcoded raw secret passwords (e.g. must allow override or use variable)
    assert "${GRAFANA_ADMIN_PASSWORD" in env_str or "GF_SECURITY_ADMIN_PASSWORD" in env_str

    # Volumes
    volumes = [str(v) for v in svc.get("volumes", [])]
    assert any("provisioning/datasources" in v for v in volumes), (
        "Must mount datasources provisioning"
    )
    assert any("provisioning/dashboards" in v for v in volumes), (
        "Must mount dashboards provisioning"
    )
    assert any("dashboards" in v for v in volumes), "Must mount dashboard definitions"
    assert any("grafana_data:/var/lib/grafana" in v for v in volumes), (
        "Must mount persistent grafana_data volume"
    )


def test_prometheus_scrape_configuration(prometheus_data: dict):
    """Verify Prometheus scrape configuration targets devops-ai:9090 on /metrics."""
    assert "scrape_configs" in prometheus_data, "Prometheus config must define scrape_configs"
    jobs = {j.get("job_name"): j for j in prometheus_data["scrape_configs"]}

    assert "devops-ai" in jobs, "Prometheus must include scrape job 'devops-ai'"
    job = jobs["devops-ai"]
    assert job.get("metrics_path") == "/metrics", "Metrics path must be '/metrics'"

    # Verify target uses service DNS name
    static_cfgs = job.get("static_configs", [])
    assert len(static_cfgs) > 0, "Job must specify static_configs"
    targets = static_cfgs[0].get("targets", [])
    assert "devops-ai:9090" in targets, (
        f"Prometheus must scrape 'devops-ai:9090' using Docker DNS, got: {targets}"
    )


def test_grafana_datasource_provisioning():
    """Verify Grafana datasource YAML correctly points to Prometheus service."""
    assert GRAFANA_DATASOURCE.is_file(), f"Datasource file missing at {GRAFANA_DATASOURCE}"
    raw = GRAFANA_DATASOURCE.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert isinstance(data, dict)

    datasources = data.get("datasources", [])
    assert len(datasources) > 0, "Must define at least one datasource"
    ds = datasources[0]
    assert ds.get("type") == "prometheus", "Datasource type must be prometheus"
    assert ds.get("url") == "http://prometheus:9090", (
        f"Datasource url must point to 'http://prometheus:9090', got: {ds.get('url')}"
    )


def test_grafana_dashboard_provisioning_and_json():
    """Verify Grafana dashboard provider and overview dashboard JSON validity."""
    assert GRAFANA_DASHBOARDS_PROV.is_file(), (
        f"Dashboards provider file missing at {GRAFANA_DASHBOARDS_PROV}"
    )
    prov_data = yaml.safe_load(GRAFANA_DASHBOARDS_PROV.read_text(encoding="utf-8"))
    providers = prov_data.get("providers", [])
    assert len(providers) > 0, "Must define at least one dashboard provider"
    provider_path = providers[0].get("options", {}).get("path", "")
    assert provider_path in (
        "/etc/grafana/dashboards",
        "/var/lib/grafana/dashboards",
        "/etc/grafana/provisioning/dashboards",
    ), f"Unexpected dashboard provider path: {provider_path}"

    # Verify devops_ai_overview.json
    assert GRAFANA_DASHBOARD_JSON.is_file(), f"Dashboard JSON missing at {GRAFANA_DASHBOARD_JSON}"
    dashboard = json.loads(GRAFANA_DASHBOARD_JSON.read_text(encoding="utf-8"))
    assert "DevOps AI" in dashboard.get("title", ""), "Dashboard title must reference DevOps AI"
    assert len(dashboard.get("panels", [])) >= 5, "Dashboard must contain visualization panels"


def test_env_production_example_structure():
    """Verify .env.production.example template exists and defines production variables with placeholders."""
    prod_env_path = REPO_ROOT / ".env.production.example"
    assert prod_env_path.is_file(), f".env.production.example must exist at {prod_env_path}"
    content = prod_env_path.read_text(encoding="utf-8")

    # Required production settings
    assert "APP_ENV=production" in content
    assert "LOG_FORMAT=json" in content
    assert "METRICS_BIND_IP=127.0.0.1" in content
    assert "PROMETHEUS_BIND_IP=127.0.0.1" in content
    assert "GRAFANA_BIND_IP=127.0.0.1" in content
    assert "OLLAMA_HOST=http://host.docker.internal:11434" in content
    assert "PROMETHEUS_MULTIPROC_DIR=/app/data/metrics_spool" in content
    assert "METRICS_PROBE_INTERVAL_SECONDS=30.0" in content
    assert "GRAFANA_ADMIN_USER=" in content
    assert "GRAFANA_ADMIN_PASSWORD=" in content

    # Ensure no unredacted live secrets are present
    assert "AIzaSy" not in content, "Real Google API keys must not be in template"
    assert "YOUR_GEMINI_API_KEY_HERE" in content


def test_compose_resource_limits_and_log_rotation(compose_data: dict):
    """Verify approved CPU/memory limits, reservations, and json-file log rotation across all services."""
    fullstack_file = REPO_ROOT / "docker-compose.fullstack.yml"
    assert fullstack_file.is_file(), f"docker-compose.fullstack.yml not found at {fullstack_file}"
    fullstack_data = yaml.safe_load(fullstack_file.read_text(encoding="utf-8"))
    assert isinstance(fullstack_data, dict)

    expected_observability = {
        "devops-ai": ("1.0", "512m", "128m", "9090"),
        "prometheus": ("1.0", "512m", "128m", "9091"),
        "grafana": ("1.0", "512m", "128m", "3000"),
        "alertmanager": ("0.25", "128m", "32m", None),
    }
    expected_fullstack = {
        "api": ("1.0", "1024m", "256m", "8000"),
        "frontend": ("0.5", "128m", "32m", "3001"),
    }

    assert set(compose_data["services"].keys()) == set(expected_observability.keys())
    assert set(fullstack_data["services"].keys()) == set(expected_fullstack.keys())

    for data, expected in (
        (compose_data, expected_observability),
        (fullstack_data, expected_fullstack),
    ):
        for svc_name, (cpus, mem_limit, mem_res, port) in expected.items():
            svc = data["services"][svc_name]
            assert str(svc.get("cpus")) == cpus
            assert svc.get("mem_limit") == mem_limit
            assert svc.get("mem_reservation") == mem_res
            assert svc.get("restart") == "unless-stopped"
            assert "healthcheck" in svc
            if port is not None:
                assert any("127.0.0.1" in str(p) and port in str(p) for p in svc.get("ports", []))
            else:
                assert "ports" not in svc

            logging_cfg = svc.get("logging", {})
            assert logging_cfg.get("driver") == "json-file"
            opts = logging_cfg.get("options", {})
            assert opts.get("max-size") == "10m"
            assert opts.get("max-file") == "3"

    assert fullstack_data["services"]["frontend"]["depends_on"]["api"]["condition"] == (
        "service_healthy"
    )
    assert {"devops_ai_api_state", "devops_ai_api_data"}.issubset(
        set(fullstack_data.get("volumes", {}).keys())
    )
    assert "devops-ai-fullstack" in fullstack_data.get("networks", {})


def test_prometheus_alerting_rules_and_wiring(compose_data: dict, prometheus_data: dict) -> None:
    """Verify Prometheus alerting rules, rule_files wiring, and Compose read-only mount."""
    assert PROMETHEUS_ALERTS.is_file(), f"prometheus/alerts.yml not found at {PROMETHEUS_ALERTS}"
    alerts_data = yaml.safe_load(PROMETHEUS_ALERTS.read_text(encoding="utf-8"))
    assert isinstance(alerts_data, dict), "prometheus/alerts.yml must parse to a dictionary"

    assert "/etc/prometheus/alerts.yml" in prometheus_data.get("rule_files", [])

    prom_volumes = [str(v) for v in compose_data["services"]["prometheus"].get("volumes", [])]
    assert "./prometheus/alerts.yml:/etc/prometheus/alerts.yml:ro" in prom_volumes

    groups = alerts_data.get("groups", [])
    assert isinstance(groups, list) and len(groups) >= 1

    rules_by_name: dict[str, dict] = {}
    for group in groups:
        assert isinstance(group.get("name"), str) and group["name"]
        for rule in group.get("rules", []):
            alert_name = rule.get("alert")
            assert isinstance(alert_name, str) and alert_name
            rules_by_name[alert_name] = rule

    expected_rules = {
        "DevOpsAITargetDown": ("critical", "1m", 'up{job="devops-ai"}'),
        "DevOpsAIAPITargetDown": ("critical", "1m", 'up{job="devops-ai-api"}'),
        "PrometheusTargetDown": ("warning", "2m", 'up{job="prometheus"}'),
        "DevOpsAIHighSystemCPU": ("warning", "5m", "devops_ai_system_cpu_usage_percent"),
        "DevOpsAIAPIHigh5xxRate": ("critical", "5m", "devops_ai_api_http_requests_total"),
        "DevOpsAITLSCertificateExpiringSoon": (
            "warning",
            "5m",
            "devops_ai_tls_cert_expiry_seconds_remaining",
        ),
        "DevOpsAITLSCertificateExpiryCritical": (
            "critical",
            "5m",
            "devops_ai_tls_cert_expiry_seconds_remaining",
        ),
        "DevOpsAITLSCertificateProbeFailed": (
            "warning",
            "5m",
            "devops_ai_tls_cert_probe_success",
        ),
    }
    assert set(rules_by_name.keys()) == set(expected_rules.keys())

    for alert_name, (severity, duration, metric_fragment) in expected_rules.items():
        rule = rules_by_name[alert_name]
        assert rule.get("for") == duration
        assert rule.get("labels", {}).get("severity") == severity
        assert metric_fragment in str(rule.get("expr", ""))
        annotations = rule.get("annotations", {})
        assert isinstance(annotations.get("summary"), str) and annotations["summary"].strip()
        assert (
            isinstance(annotations.get("description"), str) and annotations["description"].strip()
        )

    api_expr = str(rules_by_name["DevOpsAIAPIHigh5xxRate"].get("expr", ""))
    assert 'status_class="5xx"' in api_expr
    assert "clamp_min(" in api_expr
    assert "> 0.05" in api_expr
    assert "increase(devops_ai_api_http_requests_total[5m])" in api_expr
    assert ">= 10" in api_expr

    # Both standalone and full-stack Prometheus configs must load /etc/prometheus/alerts.yml
    fullstack_prom = yaml.safe_load(PROMETHEUS_FULLSTACK_CONFIG.read_text(encoding="utf-8"))
    assert "/etc/prometheus/alerts.yml" in fullstack_prom.get("rule_files", [])
    standalone_jobs = {j["job_name"] for j in prometheus_data.get("scrape_configs", [])}
    fullstack_jobs = {j["job_name"] for j in fullstack_prom.get("scrape_configs", [])}
    assert standalone_jobs == {"devops-ai", "prometheus"}
    assert fullstack_jobs == {"devops-ai", "prometheus", "devops-ai-api"}


def test_monitoring_bridge_override_and_prometheus_drift(prometheus_data: dict) -> None:
    """Verify optional monitoring bridge Compose override and full-stack Prometheus config."""
    assert BRIDGE_COMPOSE_FILE.is_file(), f"Missing {BRIDGE_COMPOSE_FILE}"
    assert PROMETHEUS_FULLSTACK_CONFIG.is_file(), f"Missing {PROMETHEUS_FULLSTACK_CONFIG}"

    bridge_data = yaml.safe_load(BRIDGE_COMPOSE_FILE.read_text(encoding="utf-8"))
    assert isinstance(bridge_data, dict)
    services = bridge_data.get("services", {})
    assert "devops-ai-network" in services["api"].get("networks", [])
    assert "devops-ai-fullstack" in services["api"].get("networks", [])

    prom_svc = services["prometheus"]
    prom_volumes = [str(v) for v in prom_svc.get("volumes", [])]
    assert "./prometheus/prometheus.fullstack.yml:/etc/prometheus/prometheus.yml:ro" in prom_volumes
    assert prom_svc["depends_on"]["devops-ai"]["condition"] == "service_healthy"
    assert prom_svc["depends_on"]["api"]["condition"] == "service_healthy"

    # Standalone prometheus.yml must not include the API scrape target
    standalone_jobs = {j["job_name"]: j for j in prometheus_data.get("scrape_configs", [])}
    assert "devops-ai-api" not in standalone_jobs

    fullstack_prom = yaml.safe_load(PROMETHEUS_FULLSTACK_CONFIG.read_text(encoding="utf-8"))
    assert isinstance(fullstack_prom, dict)
    assert fullstack_prom.get("global") == prometheus_data.get("global")
    assert fullstack_prom.get("rule_files") == prometheus_data.get("rule_files")

    fullstack_jobs = {j["job_name"]: j for j in fullstack_prom.get("scrape_configs", [])}
    assert fullstack_jobs.get("devops-ai") == standalone_jobs.get("devops-ai")
    assert fullstack_jobs.get("prometheus") == standalone_jobs.get("prometheus")

    api_job = fullstack_jobs.get("devops-ai-api")
    assert api_job is not None
    assert api_job.get("metrics_path") == "/metrics"
    assert api_job.get("static_configs", [{}])[0].get("targets") == ["api:8000"]


def test_prometheus_alert_lifecycle_unit_test_file() -> None:
    """Verify prometheus/alerts.test.yml exists, parses, and references alerts.yml."""
    assert PROMETHEUS_ALERTS_TEST.is_file(), f"Missing {PROMETHEUS_ALERTS_TEST}"
    data = yaml.safe_load(PROMETHEUS_ALERTS_TEST.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    assert "alerts.yml" in data.get("rule_files", [])
    tests = data.get("tests", [])
    assert isinstance(tests, list) and len(tests) >= 4
    tested_alerts = {
        case["alertname"] for test_group in tests for case in test_group.get("alert_rule_test", [])
    }
    assert {
        "DevOpsAIAPIHigh5xxRate",
        "DevOpsAITargetDown",
        "DevOpsAIAPITargetDown",
        "PrometheusTargetDown",
        "DevOpsAIHighSystemCPU",
        "DevOpsAITLSCertificateExpiringSoon",
        "DevOpsAITLSCertificateExpiryCritical",
        "DevOpsAITLSCertificateProbeFailed",
    }.issubset(tested_alerts)


def test_compose_tls_monitoring_environment_wiring() -> None:
    """Verify TLS_MONITOR_TARGET and TLS_MONITOR_SNI_HOSTNAME are wired only to devops-ai."""
    scenarios = [
        {
            "TLS_MONITOR_TARGET": "devops.example.com:443",
            "TLS_MONITOR_SNI_HOSTNAME": "devops.example.com",
        },
        {
            "TLS_MONITOR_TARGET": "",
            "TLS_MONITOR_SNI_HOSTNAME": "",
        },
        {
            "TLS_MONITOR_TARGET": "caddy:443",
            "TLS_MONITOR_SNI_HOSTNAME": None,
        },
        {
            "TLS_MONITOR_TARGET": "caddy:443",
            "TLS_MONITOR_SNI_HOSTNAME": "devops.example.com",
        },
    ]

    for overrides in scenarios:
        res = _run_merged_compose_config(overrides)
        if res.returncode != 0 and "unknown shorthand flag" in res.stderr:
            pytest.skip("docker compose CLI plugin unavailable in restricted sandbox")
        assert res.returncode == 0, f"Compose render failed for {overrides}: {res.stderr}"

        merged = yaml.safe_load(res.stdout)
        services = merged["services"]
        devops_env = services["devops-ai"].get("environment", {})
        assert devops_env.get("TLS_MONITOR_TARGET") == (overrides["TLS_MONITOR_TARGET"] or "")
        assert devops_env.get("TLS_MONITOR_SNI_HOSTNAME") == (
            overrides["TLS_MONITOR_SNI_HOSTNAME"] or ""
        )

        # Unrelated services must not receive TLS_MONITOR_* variables
        for other in ("prometheus", "grafana", "alertmanager", "api", "frontend", "caddy"):
            other_env = services[other].get("environment", {})
            assert "TLS_MONITOR_TARGET" not in other_env
            assert "TLS_MONITOR_SNI_HOSTNAME" not in other_env


def test_grafana_requires_non_default_credentials_and_env_example(compose_data: dict) -> None:
    """Verify Grafana has no admin/admin fallback and .env.example documents placeholders."""
    grafana_env = compose_data["services"]["grafana"].get("environment", [])
    joined = "\n".join(str(item) for item in grafana_env)
    assert ":-admin" not in joined
    assert "GRAFANA_ADMIN_USER:?" in joined
    assert "GRAFANA_ADMIN_PASSWORD:?" in joined

    devops_ai_env = "\n".join(
        str(item) for item in compose_data["services"]["devops-ai"].get("environment", [])
    )
    assert "GRAFANA_ADMIN_USER:?" in devops_ai_env
    assert "GRAFANA_ADMIN_PASSWORD:?" in devops_ai_env

    env_example = REPO_ROOT / ".env.example"
    assert env_example.is_file(), f"Missing {env_example}"
    content = env_example.read_text(encoding="utf-8")
    for required_var in (
        "GRAFANA_ADMIN_USER=REPLACE_WITH_",
        "GRAFANA_ADMIN_PASSWORD=REPLACE_WITH_",
        "DASHBOARD_SESSION_SECRET=REPLACE_WITH_",
        "DASHBOARD_COOKIE_SECURE=",
        "API_CORS_ORIGINS=",
        "API_BIND_IP=127.0.0.1",
        "GRAFANA_BIND_IP=127.0.0.1",
    ):
        assert required_var in content, f"Missing {required_var} in .env.example"
    assert "AIzaSy" not in content


def _parse_caddyfile_blocks(text: str) -> dict[str, dict]:
    """Parse a Caddyfile into comment-stripped top-level blocks and nested sub-blocks."""
    blocks: dict[str, dict] = {}
    stack: list[dict] = []

    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if line == "{":
            node = {"directives": [], "subblocks": {}}
            if not stack:
                blocks["_global"] = node
            stack.append(node)
        elif line.endswith("{"):
            name = line[:-1].strip()
            node = {"directives": [], "subblocks": {}}
            if not stack:
                blocks[name] = node
            else:
                stack[-1]["subblocks"][name] = node
            stack.append(node)
        elif line == "}":
            if not stack:
                raise ValueError("Unmatched closing brace in Caddyfile.")
            stack.pop()
        else:
            if not stack:
                raise ValueError(f"Unexpected top-level directive outside block: {line}")
            stack[-1]["directives"].append(line)

    if stack:
        raise ValueError("Unclosed block in Caddyfile.")
    return blocks


def _assert_valid_caddyfile_structure(text: str) -> None:
    """Validate required Caddyfile directives and their exact block placement."""
    blocks = _parse_caddyfile_blocks(text)
    assert "_global" in blocks, "Caddyfile must define a global options block"
    global_directives = blocks["_global"]["directives"]
    assert "email {$ACME_EMAIL}" in global_directives
    assert "admin off" in global_directives

    assert "{$APP_DOMAIN}" in blocks, "Caddyfile must define {$APP_DOMAIN} site block"
    site = blocks["{$APP_DOMAIN}"]
    assert "admin off" not in site["directives"], "admin off belongs in global block, not site"
    assert "http://{$APP_DOMAIN}" not in blocks, "HTTP-only site block would disable auto HTTPS"
    assert "encode zstd gzip" in site["directives"]
    assert "reverse_proxy frontend:8080" in site["directives"]

    tls_block = site["subblocks"].get("tls")
    assert tls_block is not None, "Site block must define tls sub-block"
    assert "protocols tls1.2 tls1.3" in tls_block["directives"]

    header_block = site["subblocks"].get("header")
    assert header_block is not None, "Site block must define header sub-block"
    assert 'Strict-Transport-Security "max-age=300"' in header_block["directives"]
    hsts_text = "\n".join(header_block["directives"])
    assert "includeSubDomains" not in hsts_text
    assert "preload" not in hsts_text

    log_block = site["subblocks"].get("log")
    assert log_block is not None, "Site block must define log sub-block"
    assert "output stdout" in log_block["directives"]
    assert "format json" in log_block["directives"]


def _run_merged_compose_config(
    env_overrides: dict[str, str | None],
) -> subprocess.CompletedProcess[str]:
    """Run `docker compose ... config` across all 4 production Compose files."""
    docker_bin = shutil.which("docker")
    assert docker_bin is not None, "docker CLI must be available for Compose validation"

    env = os.environ.copy()
    base_vars = {
        "GRAFANA_ADMIN_USER": "audituser",
        "GRAFANA_ADMIN_PASSWORD": "AuditPassword123!",
        "DASHBOARD_SESSION_SECRET": "0123456789abcdef0123456789abcdef",
        "APP_DOMAIN": "devops.example.com",
        "ACME_EMAIL": "ops@example.com",
    }
    base_vars.update({k: v for k, v in env_overrides.items() if v is not None})
    for k, v in env_overrides.items():
        if v is None:
            env.pop(k, None)
            base_vars.pop(k, None)
    env.update(base_vars)

    cmd = [
        docker_bin,
        "compose",
        "-f",
        str(COMPOSE_FILE),
        "-f",
        str(FULLSTACK_COMPOSE_FILE),
        "-f",
        str(BRIDGE_COMPOSE_FILE),
        "-f",
        str(TLS_COMPOSE_FILE),
        "config",
    ]
    return subprocess.run(cmd, cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False)


def test_tls_reverse_proxy_overlay_and_caddyfile() -> None:
    """Verify optional Caddy TLS Compose overlay and Caddyfile directive context."""
    assert TLS_COMPOSE_FILE.is_file(), f"Missing {TLS_COMPOSE_FILE}"
    assert CADDYFILE_PATH.is_file(), f"Missing {CADDYFILE_PATH}"

    tls_data = yaml.safe_load(TLS_COMPOSE_FILE.read_text(encoding="utf-8"))
    assert isinstance(tls_data, dict)
    caddy = tls_data["services"]["caddy"]
    assert caddy["image"] == "caddy:2.9.1-alpine"
    assert caddy["ports"] == ["80:80", "443:443"]
    assert not any("2019" in str(p) for p in caddy["ports"])
    assert caddy["networks"] == ["devops-ai-fullstack"]
    assert caddy["depends_on"]["frontend"]["condition"] == "service_healthy"
    assert str(caddy["cpus"]) == "0.25"
    assert caddy["mem_limit"] == "128m"
    assert caddy["logging"]["driver"] == "json-file"

    volumes = [str(v) for v in caddy["volumes"]]
    assert "./caddy/Caddyfile:/etc/caddy/Caddyfile:ro" in volumes
    assert "caddy_data:/data" in volumes
    assert "caddy_config:/config" in volumes
    assert {"caddy_data", "caddy_config"}.issubset(set(tls_data.get("volumes", {}).keys()))

    env_text = "\n".join(str(e) for e in caddy.get("environment", []))
    assert "APP_DOMAIN:?" in env_text
    assert "ACME_EMAIL:?" in env_text

    caddyfile = CADDYFILE_PATH.read_text(encoding="utf-8")
    _assert_valid_caddyfile_structure(caddyfile)

    # Negative checks: commented-out or misplaced directives must fail validation
    with pytest.raises(AssertionError):
        _assert_valid_caddyfile_structure(caddyfile.replace("admin off", "# admin off"))
    with pytest.raises(AssertionError):
        _assert_valid_caddyfile_structure(
            caddyfile.replace("admin off\n", "").replace(
                "reverse_proxy frontend:8080", "admin off\n\treverse_proxy frontend:8080"
            )
        )

    env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "APP_DOMAIN=" in env_example
    assert "ACME_EMAIL=" in env_example


def test_merged_production_compose_port_exposure_and_wiring() -> None:
    """Render full merged Compose config and verify public vs loopback-only port bindings."""
    result = _run_merged_compose_config({})
    if result.returncode != 0 and "unknown shorthand flag" in result.stderr:
        pytest.skip("docker compose CLI plugin unavailable in restricted sandbox")
    assert result.returncode == 0, f"Merged compose failed: {result.stderr}"

    merged = yaml.safe_load(result.stdout)
    services = merged["services"]
    assert {
        "devops-ai",
        "prometheus",
        "grafana",
        "alertmanager",
        "api",
        "frontend",
        "caddy",
    }.issubset(set(services.keys()))

    # Caddy is the ONLY service publishing public ports 80 and 443; admin 2019 is never published
    caddy_ports = services["caddy"].get("ports", [])
    published_caddy = {(p.get("published"), p.get("target"), p.get("host_ip")) for p in caddy_ports}
    assert (80, 80) in {(p[0], p[1]) for p in published_caddy} or ("80", 80) in {
        (str(p[0]), p[1]) for p in published_caddy
    }
    assert (443, 443) in {(p[0], p[1]) for p in published_caddy} or ("443", 443) in {
        (str(p[0]), p[1]) for p in published_caddy
    }
    assert all(str(p.get("published")) != "2019" and p.get("target") != 2019 for p in caddy_ports)

    # Loopback-only bindings for all other exposed services
    for svc_name, expected_port in (
        ("api", 8000),
        ("frontend", 3001),
        ("devops-ai", 9090),
        ("prometheus", 9091),
        ("grafana", 3000),
    ):
        ports = services[svc_name].get("ports", [])
        assert len(ports) == 1, f"{svc_name} must expose exactly one port mapping"
        assert ports[0].get("host_ip") == "127.0.0.1", f"{svc_name} must bind to 127.0.0.1"
        assert int(ports[0].get("published")) == expected_port

    # Alertmanager remains completely unexposed to the host
    assert not services["alertmanager"].get("ports"), "alertmanager must not publish host ports"

    # Caddy joins devops-ai-fullstack (same network as frontend) and depends on healthy frontend
    assert "devops-ai-fullstack" in services["caddy"].get("networks", {})
    assert "devops-ai-fullstack" in services["frontend"].get("networks", {})
    assert services["caddy"]["depends_on"]["frontend"]["condition"] == "service_healthy"

    # Caddyfile read-only mount and persistent Caddy volumes
    caddy_vols = services["caddy"].get("volumes", [])
    assert any(
        v.get("target") == "/etc/caddy/Caddyfile" and v.get("read_only") is True for v in caddy_vols
    )
    assert {"caddy_data", "caddy_config"}.issubset(set(merged.get("volumes", {}).keys()))


def test_tls_compose_negative_env_variables() -> None:
    """Verify missing or empty APP_DOMAIN / ACME_EMAIL fail Compose rendering."""
    probe = _run_merged_compose_config({})
    if probe.returncode != 0 and "unknown shorthand flag" in probe.stderr:
        pytest.skip("docker compose CLI plugin unavailable in restricted sandbox")
    assert probe.returncode == 0

    for var_name in ("APP_DOMAIN", "ACME_EMAIL"):
        missing_res = _run_merged_compose_config({var_name: None})
        assert missing_res.returncode != 0, f"Missing {var_name} must fail compose config"
        assert var_name in missing_res.stderr

        empty_res = _run_merged_compose_config({var_name: ""})
        assert empty_res.returncode != 0, f"Empty {var_name} must fail compose config"
        assert var_name in empty_res.stderr


def test_nginx_reverse_proxy_and_real_ip_configuration() -> None:
    """Verify frontend/nginx.conf preserves Caddy HTTPS scheme and trusts only Docker bridge CIDRs."""
    assert NGINX_CONF_PATH.is_file(), f"Missing {NGINX_CONF_PATH}"
    raw = NGINX_CONF_PATH.read_text(encoding="utf-8")
    lines = [ln.split("#", 1)[0].strip() for ln in raw.splitlines() if ln.split("#", 1)[0].strip()]
    cleaned = "\n".join(lines)

    # Scheme mapping from Caddy X-Forwarded-Proto
    map_match = re.search(
        r"map\s+\$http_x_forwarded_proto\s+\$forwarded_proto\s*\{([^}]+)\}", cleaned
    )
    assert map_match is not None, "nginx.conf must map $http_x_forwarded_proto to $forwarded_proto"
    map_body = map_match.group(1)
    assert "default $scheme;" in map_body
    assert "https   https;" in map_body or "https https;" in re.sub(r"\s+", " ", map_body)
    assert "http    http;" in map_body or "http http;" in re.sub(r"\s+", " ", map_body)

    # Trusted proxy CIDRs only (no wildcard or 0.0.0.0/0)
    assert "listen 8080;" in cleaned
    assert "set_real_ip_from 172.16.0.0/12;" in cleaned
    assert "set_real_ip_from 10.0.0.0/8;" in cleaned
    assert "set_real_ip_from 192.168.0.0/16;" in cleaned
    assert "set_real_ip_from 0.0.0.0/0" not in cleaned
    assert "set_real_ip_from *;" not in cleaned
    assert "real_ip_header X-Forwarded-For;" in cleaned
    assert "real_ip_recursive on;" in cleaned

    # FastAPI proxy_pass and forwarded headers inside location /api/
    api_loc = re.search(r"location\s+/api/\s*\{([^}]+)\}", cleaned)
    assert api_loc is not None, "nginx.conf must define location /api/"
    api_body = api_loc.group(1)
    assert "proxy_pass http://api:8000/api/;" in api_body
    assert "proxy_set_header Host $http_host;" in api_body
    assert "proxy_set_header X-Real-IP $remote_addr;" in api_body
    assert "proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;" in api_body
    assert "proxy_set_header X-Forwarded-Proto $forwarded_proto;" in api_body


def test_alertmanager_integration_and_safe_config(
    compose_data: dict, prometheus_data: dict
) -> None:
    """Verify internal-only Alertmanager Compose wiring and Prometheus targets."""
    assert ALERTMANAGER_CONFIG.is_file(), f"Missing {ALERTMANAGER_CONFIG}"
    am_cfg = yaml.safe_load(ALERTMANAGER_CONFIG.read_text(encoding="utf-8"))
    assert isinstance(am_cfg, dict)

    assert am_cfg.get("global", {}).get("resolve_timeout") == "5m"
    route = am_cfg.get("route", {})
    assert route.get("receiver") == "internal-null"
    assert {"alertname", "job"}.issubset(set(route.get("group_by", [])))
    assert route.get("group_wait") == "30s"
    assert route.get("group_interval") == "5m"
    assert route.get("repeat_interval") == "4h"

    sub_receivers = {r.get("receiver") for r in route.get("routes", [])}
    assert {"internal-critical", "internal-warning"}.issubset(sub_receivers)

    inhibit_rules = am_cfg.get("inhibit_rules", [])
    assert len(inhibit_rules) >= 1
    assert any(
        'alertname = "DevOpsAITargetDown"' in rule.get("source_matchers", [])
        and 'alertname = "DevOpsAIHighSystemCPU"' in rule.get("target_matchers", [])
        for rule in inhibit_rules
    )

    external_keys = {
        "webhook_configs",
        "email_configs",
        "slack_configs",
        "pagerduty_configs",
        "opsgenie_configs",
        "victorops_configs",
        "wechat_configs",
        "telegram_configs",
        "discord_configs",
        "msteams_configs",
        "msteamsv2_configs",
    }
    receivers = am_cfg.get("receivers", [])
    assert len(receivers) >= 3
    for receiver in receivers:
        assert not (set(receiver.keys()) & external_keys), (
            f"External notifier configured in {receiver.get('name')}"
        )

    services = compose_data.get("services", {})
    am_svc = services.get("alertmanager", {})
    assert am_svc.get("image") == "prom/alertmanager:v0.27.0"
    assert "devops-ai-network" in am_svc.get("networks", [])
    am_volumes = [str(v) for v in am_svc.get("volumes", [])]
    assert "./alertmanager/alertmanager.yml:/etc/alertmanager/alertmanager.yml:ro" in am_volumes
    assert "alertmanager_data:/alertmanager" in am_volumes
    assert "alertmanager_data" in compose_data.get("volumes", {})
    assert services["prometheus"]["depends_on"]["alertmanager"]["condition"] == "service_healthy"

    fullstack_prom = yaml.safe_load(PROMETHEUS_FULLSTACK_CONFIG.read_text(encoding="utf-8"))
    for prom_cfg in (prometheus_data, fullstack_prom):
        am_targets = [
            t
            for entry in prom_cfg.get("alerting", {}).get("alertmanagers", [])
            for sc in entry.get("static_configs", [])
            for t in sc.get("targets", [])
        ]
        assert "alertmanager:9093" in am_targets
