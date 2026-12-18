# Runbook: Installation & Docker Compose Deployment

## 1. Prerequisites
- Python `>= 3.10` (for local source/test execution)
- Docker Engine `>= 20.10` with Docker Compose v2 (`docker compose version`)
- Free localhost ports (when using Compose defaults): `9090` (`devops-ai`), `9091` (`prometheus`), `3000` (`grafana`)

## 2. Local Package Installation & Configuration

For local CLI or offline maintenance utilities outside Docker:

```bash
pip install -e ".[full,dev]"
```

For production containerized Compose deployment, initialize `.env` from the production template:

```bash
cp .env.production.example .env
```

Review and update mandatory values in `.env`:
- `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD` (replace `CHANGE_ME_IN_PRODUCTION_SECURE_PASSWORD`)
- `METRICS_BIND_IP=127.0.0.1`, `PROMETHEUS_BIND_IP=127.0.0.1`, `GRAFANA_BIND_IP=127.0.0.1`
- `PROMETHEUS_MULTIPROC_DIR=/app/data/metrics_spool`
- `METRICS_PROBE_INTERVAL_SECONDS=30.0`
- Optional hosted LLM secret: `GOOGLE_API_KEY` (leave unset or configure only when `DEFAULT_LLM_PROVIDER=gemini` or `ENABLE_LLM_FALLBACK=true`)

## 3. Image Build & Compose Validation

Validate interpolated configuration and build the production image (`[observability]` extras including `psutil` and `kubernetes` are installed cleanly in `Dockerfile`):

```bash
docker compose config --quiet
docker compose build devops-ai
```

To deploy a published GHCR image instead of building locally:

```bash
export DEVOPS_AI_IMAGE=ghcr.io/rahul-reddy9/ai-assisted-devops:latest
```

## 4. Starting & Verifying the Stack

```bash
docker compose up -d
docker compose ps
```

Expected healthy startup order (`condition: service_healthy`):
1. `devops-ai-metrics` (`devops-ai health check`)
2. `devops-ai-prometheus` (`http://localhost:9090/-/healthy`)
3. `devops-ai-grafana` (`http://localhost:3000/api/health`)

## 5. Health, Readiness & Prometheus Verification

Verify HTTP endpoints on loopback (`127.0.0.1`):

```powershell
(Invoke-WebRequest -UseBasicParsing http://127.0.0.1:9090/healthz).Content
(Invoke-WebRequest -UseBasicParsing http://127.0.0.1:9090/readyz).Content
(Invoke-WebRequest -UseBasicParsing http://127.0.0.1:9090/metrics).Content | Select-String "devops_ai_"
```

Confirm:
- `/readyz` returns HTTP `200` with `checks.filesystem.status == "ok"` and `checks.memory.status == "ok"`.
- Prometheus (`http://127.0.0.1:9091/api/v1/targets`) reports target `devops-ai` (`http://devops-ai:9090/metrics`) as `up`.
- Grafana (`http://127.0.0.1:3000`) loads datasource `Prometheus` (`http://prometheus:9090`) and dashboard `DevOps AI — Observability & Telemetry`.

## 6. Structured Log Inspection

`LOG_FORMAT=json` is enabled by default in both `Dockerfile` and `docker-compose.yml`. Logs write scrubbed JSON records to `stderr`:

```bash
docker compose logs -f devops-ai
docker compose logs --tail=100 prometheus grafana
```

For cross-container multiprocess telemetry testing, invoke one-off commands sharing `devops_ai_data`:

```bash
docker compose run --rm --no-deps devops-ai finops analyze --help
```

## 7. Safe Shutdown

Stop containers while preserving named volumes (`devops_ai_data`, `devops_ai_incidents`, `prometheus_data`, `grafana_data`):

```bash
docker compose down
```

Never run `docker compose down -v` in production; `-v` permanently removes all named volumes.

## 8. Full-Stack API & Frontend GHCR Deployment, Verification & Rollback

When deploying the full-stack UI and API from published GHCR images via `docker-compose.fullstack.yml`:

1. **Authenticate if packages are private:**
   ```bash
   echo "$CR_PAT" | docker login ghcr.io -u <username> --password-stdin
   ```
   *(Verify visibility and repository linkage in GitHub Package Settings after first publish.)*

2. **Verify immutable digests and OIDC provenance before deployment:**
   ```bash
   docker buildx imagetools inspect ghcr.io/rahul-reddy9/ai-assisted-devops-api:latest
   docker buildx imagetools inspect ghcr.io/rahul-reddy9/ai-assisted-devops-frontend:latest
   gh attestation verify oci://ghcr.io/rahul-reddy9/ai-assisted-devops-api@sha256:<api-digest> --owner Rahul-Reddy9
   gh attestation verify oci://ghcr.io/rahul-reddy9/ai-assisted-devops-frontend@sha256:<frontend-digest> --owner Rahul-Reddy9
   ```

3. **Deploy using matching pinned digests:**
   ```powershell
   $env:DEVOPS_AI_API_IMAGE = "ghcr.io/rahul-reddy9/ai-assisted-devops-api@sha256:<api-digest>"
   $env:DEVOPS_AI_FRONTEND_IMAGE = "ghcr.io/rahul-reddy9/ai-assisted-devops-frontend@sha256:<frontend-digest>"
   $env:DASHBOARD_SESSION_SECRET = "<strong-32-plus-char-secret>"
   docker compose -f docker-compose.fullstack.yml up -d --wait
   ```

4. **Rollback to a previous known-good pair (preserving volumes):**
   - Identify the previous known-good `@sha256:<prev-api-digest>` and `@sha256:<prev-frontend-digest>` from GitHub Actions `Publish Container Image` summaries or `docker buildx imagetools inspect`.
   - Re-export `DEVOPS_AI_API_IMAGE` and `DEVOPS_AI_FRONTEND_IMAGE` with the previous digests and run:
     ```powershell
     docker compose -f docker-compose.fullstack.yml up -d --wait
     ```
   - Never run `docker compose -f docker-compose.fullstack.yml down -v` during rollback, as `-v` deletes `devops_ai_api_state` and `devops_ai_api_data`.
