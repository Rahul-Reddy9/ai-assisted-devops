# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Isolated live E2E verification for DevOpsAIAPIHigh5xxRate alert lifecycle.

Spins up an isolated Compose project (`phase18-5xx-e2e`) using ephemeral container
storage only (no persistent named volumes), exercises real authenticated HTTP 502
responses against FastAPI, and verifies:
  5xx metric -> Prometheus scrape -> PENDING -> FIRING (for: 5m) ->
  Alertmanager internal-critical delivery -> recovery -> RESOLVED.
"""

from __future__ import annotations

import http.cookiejar
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

REPO_ROOT = Path(__file__).resolve().parent.parent
COMPOSE_PROJECT = "phase18-5xx-e2e"
API_PORT = 18000
PROM_PORT = 19091


def _run(
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    check: bool = True,
) -> str:
    proc = subprocess.run(
        cmd, input=input_text, capture_output=True, text=True, env=env, check=False
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr}")
    return proc.stdout.strip()


def _http_json(
    url: str,
    *,
    method: str = "GET",
    body: dict | None = None,
    headers: dict[str, str] | None = None,
    opener: urllib.request.OpenerDirector | None = None,
) -> tuple[int, dict | list]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    fetch = opener.open if opener else urllib.request.urlopen
    try:
        with fetch(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = {"raw": raw}
        return exc.code, parsed


def _wait_until(predicate, *, timeout_s: float, interval_s: float = 5.0, label: str) -> object:
    deadline = time.monotonic() + timeout_s
    last_err: Exception | None = None
    while time.monotonic() < deadline:
        try:
            res = predicate()
            if res:
                return res
        except Exception as exc:  # noqa: BLE001
            last_err = exc
        time.sleep(interval_s)
    raise TimeoutError(f"Timed out waiting for {label} (last_err={last_err})")


def _get_api_5xx_rule(prom_url: str) -> dict:
    status, payload = _http_json(f"{prom_url}/api/v1/rules")
    assert status == 200 and isinstance(payload, dict)
    for group in payload.get("data", {}).get("groups", []):
        for rule in group.get("rules", []):
            if rule.get("name") == "DevOpsAIAPIHigh5xxRate":
                return rule
    raise AssertionError("DevOpsAIAPIHigh5xxRate rule not found in Prometheus")


def main() -> int:
    session_secret = secrets.token_hex(32)
    admin_password = f"E2eTest!{secrets.token_hex(12)}"
    compose_env = dict(**__import__("os").environ, DASHBOARD_SESSION_SECRET=session_secret)

    with tempfile.TemporaryDirectory(prefix="phase18_5xx_e2e_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        prom_cfg = tmp_dir / "prometheus.e2e.yml"
        prom_cfg.write_text(
            "\n".join(
                [
                    "global:",
                    "  scrape_interval: 5s",
                    "  evaluation_interval: 5s",
                    "rule_files:",
                    "  - /etc/prometheus/alerts.yml",
                    "alerting:",
                    "  alertmanagers:",
                    "    - static_configs:",
                    '        - targets: ["alertmanager:9093"]',
                    "scrape_configs:",
                    '  - job_name: "devops-ai-api"',
                    '    metrics_path: "/metrics"',
                    "    scrape_interval: 5s",
                    "    static_configs:",
                    '      - targets: ["api:8000"]',
                    "        labels:",
                    '          app: "devops-ai-api"',
                    '          environment: "e2e"',
                    "",
                ]
            ),
            encoding="utf-8",
        )

        compose_file = tmp_dir / "docker-compose.e2e.yml"
        alerts_src = (REPO_ROOT / "prometheus" / "alerts.yml").as_posix()
        am_src = (REPO_ROOT / "alertmanager" / "alertmanager.yml").as_posix()
        prom_src = prom_cfg.as_posix()
        compose_file.write_text(
            "\n".join(
                [
                    "services:",
                    "  api:",
                    "    image: devops-ai-api:local",
                    f"    ports: ['127.0.0.1:{API_PORT}:8000']",
                    "    environment:",
                    "      - APP_ENV=production",
                    "      - API_HOST=0.0.0.0",
                    "      - API_PORT=8000",
                    "      - DASHBOARD_DB_PATH=/tmp/e2e_dashboard.db",
                    "      - DASHBOARD_SESSION_SECRET=${DASHBOARD_SESSION_SECRET}",
                    "      - DASHBOARD_COOKIE_SECURE=false",
                    '      - API_CORS_ORIGINS=["http://127.0.0.1:3001"]',
                    "      - RAG_VECTOR_STORE_PATH=/tmp/e2e_vector_store",
                    "      - INCIDENT_STORAGE_DIR=/tmp/e2e_incidents",
                    "      - FINOPS_STORAGE_DIR=/tmp/e2e_finops",
                    "      - OLLAMA_HOST=http://127.0.0.1:19999",
                    "    healthcheck:",
                    '      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen(\'http://127.0.0.1:8000/api/v1/health\', timeout=5).read()"]',
                    "      interval: 5s",
                    "      timeout: 5s",
                    "      retries: 10",
                    "  alertmanager:",
                    "    image: prom/alertmanager:v0.27.0",
                    "    volumes:",
                    f"      - {am_src}:/etc/alertmanager/alertmanager.yml:ro",
                    "    command:",
                    '      - "--config.file=/etc/alertmanager/alertmanager.yml"',
                    "    healthcheck:",
                    '      test: ["CMD-SHELL", "wget --no-verbose --tries=1 --spider http://localhost:9093/-/healthy || exit 1"]',
                    "      interval: 5s",
                    "      timeout: 5s",
                    "      retries: 10",
                    "  prometheus:",
                    "    image: prom/prometheus:v2.54.1",
                    f"    ports: ['127.0.0.1:{PROM_PORT}:9090']",
                    "    volumes:",
                    f"      - {prom_src}:/etc/prometheus/prometheus.yml:ro",
                    f"      - {alerts_src}:/etc/prometheus/alerts.yml:ro",
                    "    depends_on:",
                    "      api:",
                    "        condition: service_healthy",
                    "      alertmanager:",
                    "        condition: service_healthy",
                    "    healthcheck:",
                    '      test: ["CMD-SHELL", "wget --no-verbose --tries=1 --spider http://localhost:9090/-/healthy || exit 1"]',
                    "      interval: 5s",
                    "      timeout: 5s",
                    "      retries: 10",
                    "",
                ]
            ),
            encoding="utf-8",
        )

        base_cmd = ["docker", "compose", "-p", COMPOSE_PROJECT, "-f", str(compose_file)]
        try:
            print("[1/6] Starting isolated Compose project:", COMPOSE_PROJECT, flush=True)
            _run([*base_cmd, "up", "-d", "--wait", "--wait-timeout", "90"], env=compose_env)

            api_cid = _run([*base_cmd, "ps", "-q", "api"], env=compose_env)
            prom_cid = _run([*base_cmd, "ps", "-q", "prometheus"], env=compose_env)

            print("[2/6] Creating isolated ephemeral user & generating HTTP 502s...", flush=True)
            _run(
                [
                    "docker",
                    "exec",
                    "-i",
                    api_cid,
                    "devops-ai",
                    "api",
                    "create-user",
                    "--username",
                    "e2e_admin",
                    "--role",
                    "admin",
                    "--password-stdin",
                ],
                input_text=f"{admin_password}\n",
            )
            jar = http.cookiejar.CookieJar()
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
            login_status, login_payload = _http_json(
                f"http://127.0.0.1:{API_PORT}/api/v1/auth/login",
                method="POST",
                body={"username": "e2e_admin", "password": admin_password},
                headers={"Origin": "http://127.0.0.1:3001"},
                opener=opener,
            )
            assert login_status == 200 and isinstance(login_payload, dict), (
                f"Login failed: {login_status}"
            )
            csrf_token = str(login_payload["csrf_token"])

            # Allow Prometheus to scrape the baseline 2xx login sample before 5xx burst
            time.sleep(7)
            statuses: list[int] = []
            for idx in range(13):
                if idx == 1:
                    # Ensure status_class="5xx" has baseline sample (1) before burst (1 -> 13)
                    time.sleep(7)
                st, _ = _http_json(
                    f"http://127.0.0.1:{API_PORT}/api/v1/knowledge/documents/text",
                    method="POST",
                    body={
                        "filename": f"e2e_probe_{idx}.txt",
                        "content": "phase18 e2e 5xx probe",
                        "file_format": "text",
                        "run_async": False,
                    },
                    headers={
                        "Origin": "http://127.0.0.1:3001",
                        "X-CSRF-Token": csrf_token,
                    },
                    opener=opener,
                )
                statuses.append(st)
            assert all(s >= 500 for s in statuses), f"Expected 5xx statuses, got {statuses}"
            print(f"Generated {len(statuses)} HTTP {statuses[0]} responses.", flush=True)

            prom_url = f"http://127.0.0.1:{PROM_PORT}"
            print("[3/6] Waiting for Prometheus scrape & PENDING state...", flush=True)

            def _is_pending() -> dict | None:
                rule = _get_api_5xx_rule(prom_url)
                return rule if rule.get("state") == "pending" else None

            pending_rule = _wait_until(
                _is_pending, timeout_s=60, label="DevOpsAIAPIHigh5xxRate PENDING"
            )
            print(
                f"PENDING observed: activeAt={pending_rule['alerts'][0]['activeAt']} "
                f"lastEvaluation={pending_rule['lastEvaluation']}",
                flush=True,
            )

            print("[4/6] Maintaining >5% 5xx rate across for: 5m until FIRING...", flush=True)
            probe_idx = 12
            last_drip = time.monotonic()

            def _is_firing_and_delivered() -> tuple[dict, list] | None:
                nonlocal probe_idx, last_drip
                if time.monotonic() - last_drip >= 30.0:
                    for _ in range(2):
                        _http_json(
                            f"http://127.0.0.1:{API_PORT}/api/v1/knowledge/documents/text",
                            method="POST",
                            body={
                                "filename": f"e2e_probe_{probe_idx}.txt",
                                "content": "phase18 e2e 5xx probe",
                                "file_format": "text",
                                "run_async": False,
                            },
                            headers={
                                "Origin": "http://127.0.0.1:3001",
                                "X-CSRF-Token": csrf_token,
                            },
                            opener=opener,
                        )
                        probe_idx += 1
                    last_drip = time.monotonic()

                rule = _get_api_5xx_rule(prom_url)
                if rule.get("state") != "firing":
                    return None
                raw_am = _run(
                    [
                        "docker",
                        "exec",
                        prom_cid,
                        "wget",
                        "-qO-",
                        "http://alertmanager:9093/api/v2/alerts",
                    ]
                )
                am_alerts = json.loads(raw_am)
                matching = [
                    a
                    for a in am_alerts
                    if a.get("labels", {}).get("alertname") == "DevOpsAIAPIHigh5xxRate"
                ]
                return (rule, matching) if matching else None

            firing_rule, am_matches = _wait_until(
                _is_firing_and_delivered,
                timeout_s=360,
                interval_s=10,
                label="DevOpsAIAPIHigh5xxRate FIRING + Alertmanager receipt",
            )
            receivers = [r["name"] for r in am_matches[0].get("receivers", [])]
            assert "internal-critical" in receivers, f"Unexpected receivers: {receivers}"
            print(
                f"FIRING observed: lastEvaluation={firing_rule['lastEvaluation']} "
                f"Alertmanager receivers={receivers} state={am_matches[0]['status']['state']}",
                flush=True,
            )

            print(
                "[5/6] Stopping 5xx errors and waiting for RESOLVED (5m window slide)...",
                flush=True,
            )

            def _is_resolved() -> dict | None:
                rule = _get_api_5xx_rule(prom_url)
                return rule if rule.get("state") == "inactive" else None

            resolved_rule = _wait_until(
                _is_resolved,
                timeout_s=360,
                interval_s=15,
                label="DevOpsAIAPIHigh5xxRate RESOLVED",
            )
            print(
                f"RESOLVED (inactive) observed: lastEvaluation={resolved_rule['lastEvaluation']}",
                flush=True,
            )
            print("[6/6] E2E 5xx alert lifecycle PASSED.", flush=True)
            return 0
        finally:
            print("Cleaning up isolated Compose project:", COMPOSE_PROJECT, flush=True)
            _run([*base_cmd, "down", "--remove-orphans"], env=compose_env, check=False)


if __name__ == "__main__":
    sys.exit(main())
