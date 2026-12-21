# Production Networking, TLS & Operational Readiness

> **Status:** Configuration and static/unit verification are complete locally. Live runtime TLS termination, Let's Encrypt ACME issuance, and production deployment have **not** been executed yet.

---

## 1. Production Architecture & Traffic Flow

When running the full production stack (`docker-compose.yml` + `docker-compose.fullstack.yml` + `docker-compose.monitoring-bridge.yml` + `docker-compose.tls.yml`), Caddy terminates external HTTPS and forwards requests to the internal Nginx frontend, which proxies `/api/` calls to FastAPI.

```mermaid
flowchart LR
    Internet["Internet Clients (HTTPS :443 / HTTP :80)"]
    Admin["Operator via SSH Tunnel (127.0.0.1)"]

    subgraph Host["Host Loopback & Docker Networks"]
        Caddy["caddy (Caddy 2.9.1)<br/>Ports 80, 443 | admin off"]
        Frontend["frontend (Nginx :8080)<br/>Host 127.0.0.1:3001"]
        API["api (FastAPI :8000)<br/>Host 127.0.0.1:8000"]
        DevOpsAI["devops-ai (Metrics :9090)<br/>Host 127.0.0.1:9090"]
        Prom["prometheus (:9090)<br/>Host 127.0.0.1:9091"]
        Grafana["grafana (:3000)<br/>Host 127.0.0.1:3000"]
        AM["alertmanager (:9093)<br/>Internal only"]
    end

    Internet -->|"HTTPS / HTTP redirect"| Caddy
    Caddy -->|"HTTP reverse_proxy (devops-ai-fullstack)"| Frontend
    Frontend -->|"proxy_pass /api/ + X-Forwarded-*"| API
    Prom -->|"Scrape /metrics (devops-ai-network)"| API
    Prom -->|"Scrape /metrics (devops-ai-network)"| DevOpsAI
    Prom -->|"Alerts"| AM
    Grafana -->|"PromQL"| Prom
    Admin -.->|"SSH -L"| Grafana
    Admin -.->|"SSH -L"| Prom
```

### Merged Compose Port-Exposure & Network Boundaries

| Service | Container Port | Host Binding | Exposure Tier | Networks |
|---|---|---|---|---|
| `caddy` | `80`, `443` | `0.0.0.0:80`, `0.0.0.0:443` (admin `2019` unpublished, `admin off`) | **Public** | `devops-ai-fullstack` |
| `frontend` | `8080` | `127.0.0.1:3001` | **Loopback-only** | `devops-ai-fullstack` |
| `api` | `8000` | `127.0.0.1:8000` | **Loopback-only** | `devops-ai-fullstack`, `devops-ai-network` |
| `devops-ai` | `9090` | `127.0.0.1:9090` | **Loopback-only** | `devops-ai-network` |
| `prometheus` | `9090` | `127.0.0.1:9091` | **Loopback-only** (SSH tunnel) | `devops-ai-network` |
| `grafana` | `3000` | `127.0.0.1:3000` | **Loopback-only** (SSH tunnel) | `devops-ai-network` |
| `alertmanager` | `9093` | None | **Internal-only** | `devops-ai-network` |

### Header & IP Forwarding Chain

1. **Caddy (`caddy/Caddyfile`)**: Terminates TLS (`protocols tls1.2 tls1.3`), enforces `Strict-Transport-Security "max-age=300"`, compresses with `zstd`/`gzip`, logs JSON to `stdout`, and proxies to `frontend:8080` with `X-Forwarded-For` and `X-Forwarded-Proto`.
2. **Frontend Nginx (`frontend/nginx.conf`)**: Accepts real client IPs only from Docker private subnets (`set_real_ip_from 172.16.0.0/12;`, `10.0.0.0/8;`, `192.168.0.0/16;` with `real_ip_header X-Forwarded-For;`, `real_ip_recursive on;`), preserves Caddy's scheme via `map $http_x_forwarded_proto $forwarded_proto`, and passes `Host $http_host`, `X-Real-IP $remote_addr`, `X-Forwarded-For $proxy_add_x_forwarded_for`, and `X-Forwarded-Proto $forwarded_proto` to `http://api:8000/api/`.
3. **FastAPI (`src/devops_ai/api/app.py`)**: Validates `Host` via `TrustedHostMiddleware` (`ALLOWED_HOSTS`) and honors `X-Forwarded-*` headers only from `TRUSTED_PROXY_IPS`.

---

## 2. Production Prerequisites & Pre-Deployment Checklist

### Domain & DNS (Mandatory for Public TLS)
- [ ] Registered domain owned by operator with public `A`/`AAAA` DNS records pointing to the host IP.
- [ ] DNS propagation verified externally (`dig +short <APP_DOMAIN>`).
- [ ] `APP_DOMAIN` set to the exact FQDN (no scheme or wildcard).
- [ ] `ACME_EMAIL` set to a valid operations email for Let's Encrypt notifications.
- [ ] Inbound ports `80/tcp` and `443/tcp` reachable from the internet for ACME HTTP-01 / TLS-ALPN-01 challenges.

### Application Configuration
- [ ] **Mandatory:** `APP_ENV=production`
- [ ] **Mandatory:** `DASHBOARD_SESSION_SECRET` (random, `>= 32` non-placeholder characters, e.g. `openssl rand -hex 32`).
- [ ] **Mandatory:** `DASHBOARD_COOKIE_SECURE=true` (required behind HTTPS).
- [ ] **Mandatory:** `API_CORS_ORIGINS=["https://<APP_DOMAIN>"]` (no `*` wildcard).
- [ ] **Mandatory:** `ALLOWED_HOSTS=["<APP_DOMAIN>"]` (no `*` wildcard).
- [ ] **Mandatory:** `TRUSTED_PROXY_IPS=["172.16.0.0/12"]` (or exact Docker bridge CIDR; never `*`).
- [ ] **Mandatory (observability stack):** `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD` set to unique non-default credentials.
- [ ] **Optional (recommended):** `TLS_MONITOR_TARGET=<APP_DOMAIN>:443` (or `caddy:443` with `TLS_MONITOR_SNI_HOSTNAME=<APP_DOMAIN>`).

### Infrastructure & Security Prerequisites
- [ ] Host firewall allows `80/tcp`, `443/tcp`, and restricted SSH (`22/tcp`) only; ports `3000`, `3001`, `8000`, `9090`, `9091` remain loopback-only (`127.0.0.1`).
- [ ] Persistent Docker volumes (`caddy_data`, `caddy_config`, `devops_ai_api_state`, `devops_ai_api_data`, `devops_ai_data`, `devops_ai_incidents`, `prometheus_data`, `grafana_data`, `alertmanager_data`) backed by sufficient disk space and scheduled offline backups.
- [ ] Host time synchronization (`chrony` / `systemd-timesyncd`) active (critical for TLS `notAfter` and ACME).
- [ ] No secrets or `.env` files committed to Git.

---

## 3. TLS Configuration & Certificate Lifecycle Runbook

### Configuration & Metrics
- **Caddyfile (`caddy/Caddyfile`):**
  - Global block: `email {$ACME_EMAIL}`, `admin off`.
  - Site block `{$APP_DOMAIN}`: automatic HTTPS + HTTP-to-HTTPS redirect, `tls { protocols tls1.2 tls1.3 }`, `header { Strict-Transport-Security "max-age=300" }` (conservative initial max-age without `includeSubDomains` or `preload`), `encode zstd gzip`, JSON logging, `reverse_proxy frontend:8080`.
  - Persistent volumes: `caddy_data:/data` (certificates & ACME keys) and `caddy_config:/config`.
- **TLS Monitoring (`TLSCertificateMonitor`):**
  - `TLS_MONITOR_TARGET`: Connection endpoint (`host` or `host:port`, e.g., `devops.example.com:443` or internal `caddy:443`). Empty disables monitoring.
  - `TLS_MONITOR_SNI_HOSTNAME`: Optional SNI `server_hostname` override (needed when probing `caddy:443` over the Docker network for a certificate issued to `APP_DOMAIN`).
  - **Metrics (`devops-ai:9090/metrics`):**
    - `devops_ai_tls_cert_probe_success{target}` (`1` = verified trusted cert, `0` = failed or expired)
    - `devops_ai_tls_cert_expired{target}` (`1` = expired cert detected via `X509_V_ERR_CERT_HAS_EXPIRED`, `0` = not expired or unknown)
    - `devops_ai_tls_cert_expiry_timestamp_seconds{target}` (UTC epoch seconds)
    - `devops_ai_tls_cert_expiry_seconds_remaining{target}` (seconds remaining; negative if expired)

### Certificate State Matrix

| State | `probe_success` | `cert_expired` | Expiry Gauges | Alert Fired |
|---|---|---|---|---|
| **Healthy (`>= 14d`)** | `1` | `0` | Present (`>= 1209600`) | None |
| **Expiring (`3d..14d`)** | `1` | `0` | Present (`259200..1209599`) | `DevOpsAITLSCertificateExpiringSoon` (`warning`) |
| **Critical (`< 3d`)** | `1` | `0` | Present (`< 259200`) | `DevOpsAITLSCertificateExpiryCritical` (`critical`) |
| **Expired** | `0` | `1` | Present (`< 0`, diagnostic) | `DevOpsAITLSCertificateExpiryCritical` (`critical`) |
| **Untrusted / Mismatch / Timeout** | `0` | `0` | Removed (anti-stale) | `DevOpsAITLSCertificateProbeFailed` (`warning`) |
| **Monitoring Disabled** | Absent | Absent | Absent | None |

### Operational Procedures (Caddy & TLS)
1. **Initial Setup:** Populate `.env` from `.env.example`, verify DNS points to host, and run the combined Compose stack.
2. **Check Certificate Status:** `openssl s_client -connect <APP_DOMAIN>:443 -servername <APP_DOMAIN> </dev/null 2>/dev/null | openssl x509 -noout -dates -subject -issuer`
3. **Renewal Expectations:** Caddy renews 90-day Let's Encrypt certificates automatically at ~2/3 lifetime (~30 days before expiry). *Note: Live ACME issuance/renewal has not been runtime-tested in this repo.*
4. **Warning (< 14d) / Critical (< 3d) / Failed Renewal:** Inspect `docker compose logs --tail 100 caddy` for ACME errors, verify DNS and inbound ports `80`/`443`, check `caddy_data` disk space, and confirm Let's Encrypt rate limits before restarting `caddy`.
5. **Failed Probe:** Verify `TLS_MONITOR_TARGET`, `TLS_MONITOR_SNI_HOSTNAME`, and network reachability from `devops-ai-metrics`.
6. **Preserve `caddy_data`:** Never run `docker compose down -v` or delete `caddy_data` during troubleshooting; doing so discards valid certificates and risks ACME rate limits.

---

## 4. Security Configuration & Network Hardening

- **TrustedHostMiddleware & `ALLOWED_HOSTS`:** Rejects unexpected `Host` headers in FastAPI (`src/devops_ai/api/app.py`).
- **Trusted Proxy Isolation (`TRUSTED_PROXY_IPS` & Nginx `set_real_ip_from`):** FastAPI and Nginx trust `X-Forwarded-For` / `X-Forwarded-Proto` only from Docker bridge private CIDRs (`172.16.0.0/12`, `10.0.0.0/8`, `192.168.0.0/16`). Any container on the same Docker bridge network is within this trust boundary; external clients cannot spoof forwarded headers through Caddy/Nginx.
- **Session, CSRF & CORS:** `DASHBOARD_COOKIE_SECURE=true` enforces HTTPS-only session cookies; `API_CORS_ORIGINS` rejects `*`; `DASHBOARD_SESSION_SECRET` requires `>= 32` non-placeholder characters in production.
- **Caddy & Monitoring Hardening:** `admin off` disables Caddy's admin/metrics API; `/metrics`, Prometheus (`9091`), and Grafana (`3000`) remain loopback-only (`127.0.0.1`) with no unauthenticated public exposure; `alertmanager` (`9093`) has no host port.
- **Remaining Security Limitations:** Host OS firewalling, live TLS/ACME validation, image digest pinning, and external Alertmanager authentication/notifiers are not enforced by this repository.

---

## 5. Operator Runbook (Future Operational Commands — Do Not Run During Audit/Docs Phases)

1. **Pre-deployment validation:**
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.fullstack.yml -f docker-compose.monitoring-bridge.yml -f docker-compose.tls.yml config --quiet
   ```
2. **Start full production stack (future deployment):**
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.fullstack.yml -f docker-compose.monitoring-bridge.yml -f docker-compose.tls.yml up -d
   ```
3. **Check service health:** `docker compose ... ps` and `curl -fsS http://127.0.0.1:8000/api/v1/health`
4. **Check TLS certificate status:** `openssl s_client -connect <APP_DOMAIN>:443 -servername <APP_DOMAIN> </dev/null 2>/dev/null | openssl x509 -noout -dates`
5. **Check Prometheus targets & alerts:** `curl -fsS http://127.0.0.1:9091/api/v1/targets` and `curl -fsS http://127.0.0.1:9091/api/v1/rules`
6. **Access Grafana securely from workstation:** `ssh -L 3000:127.0.0.1:3000 -L 9091:127.0.0.1:9091 <user>@<server-ip>` then open `http://127.0.0.1:3000`.
7. **Inspect logs:** `docker compose logs --tail 100 caddy frontend api devops-ai`
8. **Safe service restart:** `docker compose ... restart <service>` (never `down -v`).
9. **Rollback:** Check out previous known-good Git tag/commit, re-validate `docker compose ... config --quiet`, and run `docker compose ... up -d --build` (restoring volumes from backup if schema/data changed).

---

## 6. Production-Readiness Matrix

| Area | Current Implementation | Verification Evidence | Remaining Limitation | Required Action Before Production |
|---|---|---|---|---|
| **TLS configuration** | `caddy/Caddyfile` + `docker-compose.tls.yml` | Static parser & Compose tests pass | No live runtime TLS test | Deploy on public host and verify HTTPS |
| **Caddy runtime validation** | `caddy:2.9.1-alpine` config + healthcheck | `Caddyfile` block tests pass | `caddy` binary not installed locally | Run `caddy validate` in container/host |
| **Nginx runtime validation** | `frontend/nginx.conf` real-IP + proxy | Directive/header unit tests pass | `nginx` binary not installed locally | Run `nginx -t` inside frontend container |
| **Certificate issuance & renewal** | Automatic HTTPS + `caddy_data` volume | Config & volume mounts verified | ACME issuance/renewal untested | Verify Let's Encrypt issuance on live domain |
| **TLS certificate monitoring** | `TLSCertificateMonitor` + 4 gauges | Mocked unit & lifecycle tests pass | Live handshake probe untested | Set `TLS_MONITOR_TARGET` and verify `/metrics` |
| **Prometheus alert validation** | 3 TLS rules + 5 Phase 17/18 rules | YAML structure tests + CI `promtool` job | `promtool` not installed locally | Run CI `promtool test rules` |
| **Public port isolation** | Caddy `80/443`; others `127.0.0.1` or internal | Merged Compose YAML audit passes | Host firewall not managed by repo | Configure host firewall (`ufw`/`iptables`/SG) |
| **Trusted proxy validation** | `TRUSTED_PROXY_IPS` + Nginx `set_real_ip_from` | API & Nginx unit tests pass | Live proxy-chain IP test not run | Verify real client IP in API logs behind Caddy |
| **Grafana credentials** | Required env vars, no `admin/admin` | Compose & `.env.example` tests pass | Initial DB password sticks across restarts | Rotate via Grafana UI/API if volume exists |
| **Application secrets** | `DASHBOARD_SESSION_SECRET` `>= 32` chars | Production validator tests pass | Operator must generate `.env` | Generate unique secrets prior to startup |
| **Automated backups** | Manual offline `tar` procedures documented | Runbook documented | No automated backup scheduler | Implement cron/systemd/cloud backup job |
| **Restore testing** | Restore procedure documented | Not executed in this phase | Untested restore drill | Perform periodic restore drill to staging |
| **Certificate expiry monitoring** | Opt-in `TLS_MONITOR_TARGET` + alerts | Mocked tests pass | Requires target env var in `.env` | Set `TLS_MONITOR_TARGET` in production `.env` |
| **Docker image digest pinning** | Version tags (`caddy:2.9.1-alpine`, etc.) | Compose YAML validated | Digests not pinned | Pin SHA256 digests if required by policy |
| **AWS deployment readiness** | Local Docker Compose & K8s manifests | Local Compose config validated | No AWS IaC/ECS/EKS deployment | Provision target cloud infra & DNS |
