# DevOps AI — Monitoring & Alerting Operational Runbooks

> **Scope:** Covers Prometheus (`prometheus/prometheus.yml`, `prometheus/prometheus.fullstack.yml`, `prometheus/alerts.yml`), Alertmanager (`alertmanager/alertmanager.yml`), Grafana (`grafana/dashboards/devops_ai_alerting_and_api.json`), and FastAPI `/metrics` (`src/devops_ai/api/app.py`).
>
> **Notification Mode:** **Internal-only.** No external Email, Slack, Microsoft Teams, or Webhook receivers are configured.

---

## 1. Alertmanager Architecture & Routing

- **Service:** `alertmanager` (`prom/alertmanager:v0.27.0`, container `devops-ai-alertmanager`) on `devops-ai-network`, listening internally on `alertmanager:9093` with **no public host port**.
- **Persistence:** `alertmanager_data:/alertmanager` stores silences and notification logs across restarts; `alertmanager/alertmanager.yml` is mounted read-only (`:ro`).
- **Grouping & Timings:**
  - `group_by: ["alertname", "job"]`
  - `group_wait: 30s`, `group_interval: 5m`, `repeat_interval: 4h` (default / `warning`), `repeat_interval: 1h` (`critical`).
- **Severity Routes:**
  - `severity = "critical"` → `internal-critical`
  - `severity = "warning"` → `internal-warning`
  - Unmatched → `internal-null`
- **Inhibition:** When `DevOpsAITargetDown` (`severity = "critical"`) is firing, `DevOpsAIHighSystemCPU` (`severity = "warning"`) is suppressed for the same `instance`.

---

## 2. Alert Runbooks

### 2.1 `DevOpsAITargetDown`
- **Meaning:** Prometheus cannot scrape the `devops-ai` metrics daemon (`devops-ai:9090/metrics`).
- **Severity & Trigger:** `critical` — `up{job="devops-ai"} == 0` for `1m`.
- **Likely Causes:** `devops-ai-metrics` container stopped/crashed, healthcheck failing, or `devops-ai-network` DNS/network disruption.
- **Initial Diagnostics:**
  - Check container state and logs:
    ```powershell
    docker compose -f docker-compose.yml ps
    docker logs --tail 50 devops-ai-metrics
    ```
  - Prometheus query: `up{job="devops-ai"}`
  - Grafana: **DevOps AI — API & Alerting** → *DevOps AI Target* stat panel.
- **Safe Recovery:** Restart the service without removing volumes:
  ```powershell
  docker compose -f docker-compose.yml restart devops-ai
  ```
- **Resolution Criteria:** `up{job="devops-ai"} == 1` across subsequent `5s` scrapes.
- **Escalation:** Escalate if container repeatedly restarts (`OOMKilled` or crash loop) after inspecting logs.
- **False-Positive Considerations:** Expected briefly during planned restarts; `for: 1m` suppresses sub-minute restarts.

---

### 2.2 `PrometheusTargetDown`
- **Meaning:** Prometheus self-scrape (`localhost:9090/metrics`) is failing.
- **Severity & Trigger:** `warning` — `up{job="prometheus"} == 0` for `2m`.
- **Likely Causes:** Prometheus process overloaded, TSDB WAL replay stall, or container resource exhaustion (`mem_limit: 512m`).
- **Initial Diagnostics:**
  ```powershell
  docker logs --tail 50 devops-ai-prometheus
  Invoke-RestMethod http://127.0.0.1:9091/-/healthy
  ```
  - Prometheus query: `up{job="prometheus"}`
  - Grafana: **DevOps AI — API & Alerting** → *Prometheus Target* stat panel.
- **Safe Recovery:** Restart Prometheus (preserves `prometheus_data` volume):
  ```powershell
  docker compose -f docker-compose.yml restart prometheus
  ```
- **Resolution Criteria:** `up{job="prometheus"} == 1` and `/-/healthy` returns HTTP 200.
- **Escalation:** Escalate if TSDB corruption or recurring OOM occurs.
- **False-Positive Considerations:** Brief WAL replay on cold startup; `for: 2m` filters normal startup.

---

### 2.3 `DevOpsAIHighSystemCPU`
- **Meaning:** Host/VM-level CPU utilization (`psutil.cpu_percent` via `devops_ai_system_cpu_usage_percent`, **not** per-container cAdvisor CPU) averaged above 85% over 5 minutes.
- **Severity & Trigger:** `warning` — `avg_over_time(devops_ai_system_cpu_usage_percent[5m]) > 85` for `5m`.
- **Likely Causes:** Heavy host/WSL2 workload, concurrent LLM inference/embedding tasks, or runaway host processes.
- **Initial Diagnostics:**
  - Prometheus query: `devops_ai_system_cpu_usage_percent` and `avg_over_time(devops_ai_system_cpu_usage_percent[5m])`
  - Grafana: **DevOps AI — API & Alerting** → *Host System CPU Utilization*.
  - Check host/container CPU usage: `docker stats --no-stream`
- **Safe Recovery:** Identify heavy host processes or pause non-critical batch jobs.
- **Resolution Criteria:** `avg_over_time(devops_ai_system_cpu_usage_percent[5m]) <= 85`.
- **Escalation:** Escalate to infrastructure owner if sustained > 85% degrades API latency or healthchecks.
- **False-Positive Considerations:** Measures host/VM CPU, not individual container CPU quotas; short bursts < 5m do not fire.

---

### 2.4 `DevOpsAIAPIHigh5xxRate`
- **Meaning:** FastAPI HTTP 5xx server-error rate exceeded 5% over 5 minutes with at least 10 total requests (requires combined monitoring bridge `docker-compose.monitoring-bridge.yml`).
- **Severity & Trigger:** `critical` — `(sum(rate(devops_ai_api_http_requests_total{status_class="5xx"}[5m])) / clamp_min(sum(rate(devops_ai_api_http_requests_total[5m])), 1e-9)) > 0.05 and sum(increase(devops_ai_api_http_requests_total[5m])) >= 10` for `5m`.
- **Likely Causes:** Unhandled API exceptions, downstream Ollama/GitHub/SQLite failures (`500`/`502`/`503`), or misconfigured environment variables.
- **Initial Diagnostics:**
  ```powershell
  docker logs --tail 100 devops-ai-api
  Invoke-RestMethod http://127.0.0.1:8000/api/v1/health
  ```
  - Prometheus queries:
    - `sum by (route, status_class) (rate(devops_ai_api_http_requests_total[5m]))`
    - `sum(increase(devops_ai_api_http_requests_total[5m]))`
  - Grafana: **DevOps AI — API & Alerting** → *API Request Rate by Status Class* and *API 5xx Error Ratio (%)*.
- **Safe Recovery:** Inspect traceback/error code in `devops-ai-api` logs, verify dependent services, and restart `api` if needed:
  ```powershell
  docker compose -f docker-compose.yml -f docker-compose.fullstack.yml -f docker-compose.monitoring-bridge.yml restart api
  ```
- **Resolution Criteria:** 5xx ratio drops `<= 5%` over `[5m]` and alert transitions from `firing` to `inactive`.
- **Escalation:** Escalate immediately if 5xx errors persist across core `/api/v1/*` routes after restart.
- **False-Positive Considerations:** Protected by `>= 10` request volume gate in `5m` and `for: 5m`; in standalone mode (`docker-compose.yml` only), `devops_ai_api_http_requests_total` is absent and the alert remains inactive.

---

### 2.5 `DevOpsAIAPITargetDown`
- **Meaning:** Prometheus cannot scrape the FastAPI `/metrics` endpoint (`api:8000/metrics`) in combined monitoring mode (`docker-compose.monitoring-bridge.yml`).
- **Severity & Trigger:** `critical` — `up{job="devops-ai-api"} == 0` for `1m`.
- **Likely Causes:** `devops-ai-api` container stopped, crashed, failed startup healthcheck, or `devops-ai-network` DNS/bridge connectivity issue.
- **Initial Diagnostics:**
  ```powershell
  docker compose -f docker-compose.yml -f docker-compose.fullstack.yml -f docker-compose.monitoring-bridge.yml ps
  docker logs --tail 50 devops-ai-api
  ```
  - Prometheus query: `up{job="devops-ai-api"}`
  - Grafana: **DevOps AI — API & Alerting** → *API Target (Bridge)* stat panel.
- **Safe Recovery:** Restart the `api` service without removing volumes:
  ```powershell
  docker compose -f docker-compose.yml -f docker-compose.fullstack.yml -f docker-compose.monitoring-bridge.yml restart api
  ```
- **Resolution Criteria:** `up{job="devops-ai-api"} == 1` across subsequent `15s` scrapes and `/api/v1/health` returns HTTP 200.
- **Escalation:** Escalate immediately if `devops-ai-api` enters a crash loop or fails `DASHBOARD_SESSION_SECRET` / SQLite startup checks.
- **False-Positive Considerations:** In standalone mode (`docker-compose.yml` only), `devops-ai-api` is not a configured scrape job, so `up{job="devops-ai-api"}` produces no time series and this alert never fires falsely.

---

### 2.6 `DevOpsAITLSCertificateExpiringSoon`
- **Meaning:** The monitored TLS certificate expires in less than 14 days (`1209600s`) and at least 3 days (`259200s`).
- **Severity & Trigger:** `warning` — `devops_ai_tls_cert_probe_success == 1 and devops_ai_tls_cert_expiry_seconds_remaining < 1209600 and devops_ai_tls_cert_expiry_seconds_remaining >= 259200` for `5m`.
- **Likely Causes:** Caddy automatic ACME renewal (~30 days before expiry) was delayed or blocked by DNS, port `80`/`443` reachability, or temporary Let's Encrypt rate limits.
- **Initial Diagnostics:**
  ```powershell
  docker compose -f docker-compose.fullstack.yml -f docker-compose.tls.yml logs --tail 100 caddy
  ```
  - Prometheus query: `devops_ai_tls_cert_expiry_seconds_remaining / 86400`
- **Safe Recovery:** Fix DNS/firewall/ACME challenge reachability; do **not** delete `caddy_data`. Restart `caddy` only if needed after fixing root cause.
- **Verification:** `devops_ai_tls_cert_expiry_seconds_remaining >= 1209600` and `devops_ai_tls_cert_probe_success == 1`.
- **False-Positive / Stale-Metric Considerations:** Guarded by `probe_success == 1` and `>= 259200` (non-overlapping with critical). Emits no series when `TLS_MONITOR_TARGET` is unset.

---

### 2.7 `DevOpsAITLSCertificateExpiryCritical`
- **Meaning:** The monitored TLS certificate is already expired (`devops_ai_tls_cert_expired == 1`) or expires in less than 3 days (`259200s`).
- **Severity & Trigger:** `critical` — `(devops_ai_tls_cert_probe_success == 1 and devops_ai_tls_cert_expiry_seconds_remaining < 259200) or devops_ai_tls_cert_expired == 1` for `5m`.
- **Likely Causes:** Prolonged ACME renewal failure, expired certificate still served, or `caddy_data` volume issue.
- **Initial Diagnostics:**
  ```powershell
  docker compose -f docker-compose.fullstack.yml -f docker-compose.tls.yml logs --tail 100 caddy
  openssl s_client -connect <APP_DOMAIN>:443 -servername <APP_DOMAIN> </dev/null 2>/dev/null | openssl x509 -noout -dates
  ```
  - Prometheus queries: `devops_ai_tls_cert_expired`, `devops_ai_tls_cert_expiry_seconds_remaining`
- **Safe Recovery:** Restore port `80`/`443` ACME challenge access, verify `caddy_data` disk space and permissions, and restart `caddy` without `-v`.
- **Verification:** `devops_ai_tls_cert_probe_success == 1`, `devops_ai_tls_cert_expired == 0`, and `devops_ai_tls_cert_expiry_seconds_remaining >= 1209600`.
- **False-Positive / Stale-Metric Considerations:** Already-expired certificates set `cert_expired=1` via `X509_V_ERR_CERT_HAS_EXPIRED` diagnostic inspection rather than triggering `ProbeFailed`.

---

### 2.8 `DevOpsAITLSCertificateProbeFailed`
- **Meaning:** `TLSCertificateMonitor` could not verify or reach `TLS_MONITOR_TARGET` for 5 minutes (network timeout, connection refused, untrusted CA, or hostname mismatch), excluding expired certificates.
- **Severity & Trigger:** `warning` — `devops_ai_tls_cert_probe_success == 0 and devops_ai_tls_cert_expired == 0` for `5m`.
- **Likely Causes:** `caddy` down, DNS/network issue between `devops-ai-metrics` and `TLS_MONITOR_TARGET`, missing `TLS_MONITOR_SNI_HOSTNAME` when probing `caddy:443`, or self-signed/untrusted certificate.
- **Initial Diagnostics:**
  ```powershell
  docker compose logs --tail 50 devops-ai | Select-String "TLS certificate"
  ```
  - Prometheus queries: `devops_ai_tls_cert_probe_success`, `devops_ai_tls_cert_expired`
- **Safe Recovery:** Verify `TLS_MONITOR_TARGET` and `TLS_MONITOR_SNI_HOSTNAME`, check `caddy` health, and confirm network connectivity. Note: on generic failure, `expiry_timestamp_seconds` and `seconds_remaining` are removed so stale values are not displayed as current.
- **Verification:** `devops_ai_tls_cert_probe_success == 1` and fresh `devops_ai_tls_cert_expiry_seconds_remaining` appears.
- **False-Positive / Stale-Metric Considerations:** Never fires when `TLS_MONITOR_TARGET` is empty (unmonitored) or when the certificate is expired (`cert_expired == 1`).

---

## 3. Operational Procedures

### Inspecting Active Alerts, Targets & Alertmanager
- **Prometheus targets:** `Invoke-RestMethod http://127.0.0.1:9091/api/v1/targets`
- **Prometheus rules & active alerts:** `Invoke-RestMethod http://127.0.0.1:9091/api/v1/rules`
- **Alertmanager discovered:** `Invoke-RestMethod http://127.0.0.1:9091/api/v1/alertmanagers`
- **Alertmanager internal alerts & health:**
  ```powershell
  docker exec devops-ai-prometheus wget -qO- http://alertmanager:9093/-/healthy
  docker exec devops-ai-alertmanager amtool alert --alertmanager.url=http://localhost:9093
  ```
- **Grafana verification:** Open `http://127.0.0.1:3000` (bound to loopback `127.0.0.1`) → **Dashboards → DevOps AI → DevOps AI — API & Alerting**.

### Troubleshooting Missing Metrics
- **`up{job="devops-ai-api"}` shows `NOT CONFIGURED` / No Data:** Expected when running standalone `docker-compose.yml`. To scrape FastAPI `/metrics`, stop standalone stacks and start the combined bridge:
  ```powershell
  docker compose -f docker-compose.yml -f docker-compose.fullstack.yml -f docker-compose.monitoring-bridge.yml up -d
  ```
- **`/metrics` not counted in API request totals:** Intentional — `/metrics` and `/api/v1/health*` are excluded in `dashboard_metrics_excluded_routes` (`src/devops_ai/core/config.py`) to prevent self-scrape skew.

### Safe Maintenance, Restarts & Data Preservation
- **Never run `docker compose down -v` during routine maintenance** — `-v` deletes persistent named volumes (`prometheus_data`, `grafana_data`, `alertmanager_data`, `devops_ai_data`, `devops_ai_api_state`, `devops_ai_api_data`).
- **Safe stop:** `docker compose -f docker-compose.yml down` (or include `-f docker-compose.fullstack.yml -f docker-compose.monitoring-bridge.yml` for combined mode).
- **Backup recommendation:** Stop containers cleanly (`down` without `-v`) or use a temporary read-only container (`docker run --rm -v <volume>:/src:ro ... tar czf ...`) to back up `alertmanager_data`, `prometheus_data`, and `grafana_data`.

### Troubleshooting Prometheus ↔ Alertmanager Connectivity
1. Verify `devops-ai-alertmanager` is healthy: `docker inspect devops-ai-alertmanager --format "{{.State.Health.Status}}"`
2. Verify DNS from Prometheus: `docker exec devops-ai-prometheus wget -qO- http://alertmanager:9093/-/healthy`
3. Validate config syntax:
   ```powershell
   docker run --rm --entrypoint amtool -v "${PWD}/alertmanager:/etc/alertmanager:ro" prom/alertmanager:v0.27.0 check-config /etc/alertmanager/alertmanager.yml
   ```

### Future External Notification Expansion (Not Implemented)
When external notifications (Slack, Teams, Email, Webhook) are later authorized:
- Add `send_resolved: true` inside the notifier block.
- Supply webhook URLs/SMTP credentials at runtime via mounted secret files or `--config.expand-env` — **never commit credentials or webhook URLs to Git**.
