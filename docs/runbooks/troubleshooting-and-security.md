# Runbook: Troubleshooting & Security Operations

## 1. Incident Troubleshooting Matrix

| Symptom | Verification Command | Likely Cause & Action |
|---|---|---|
| `/readyz` reports `checks.memory.status == "warning"` with `No module named 'psutil'` | `docker compose exec -T devops-ai python -c "import psutil"` | Outdated image built without `[observability]`. Rebuild via `docker compose build devops-ai && docker compose up -d`. |
| `/readyz` returns HTTP `503` (`filesystem: failed`) | `docker compose exec -T devops-ai test -w /tmp` | Missing writable `/tmp` mount (especially in K8s with `readOnlyRootFilesystem: true`). Ensure `emptyDir` is mounted at `/tmp`. |
| Multiprocess CLI metrics missing on `/metrics` | `docker compose exec -T devops-ai env \| grep PROMETHEUS_MULTIPROC_DIR` and `ls -la /app/data/metrics_spool` | `PROMETHEUS_MULTIPROC_DIR` unset prior to Python startup or `/app/data` not owned by UID `10001`. Check `metrics.is_multiprocess_enabled()` and `/app/data` permissions (`10001:10001`). |
| `devops_ai_docker_available` or `devops_ai_k8s_available` is `0.0` | `docker compose logs devops-ai \| grep -i probe` | Expected inside hardened containers without Docker socket mount or Kubernetes token (`automountServiceAccountToken: false`). Probes enter exponential backoff up to `METRICS_PROBE_INTERVAL_SECONDS * 16` / `300s`. |
| `devops_ai_provider_health_status{provider="ollama"}` is `0.0` | `docker compose exec -T devops-ai python -c "from devops_ai.llm.ollama_provider import OllamaProvider; print(OllamaProvider().check_health(verify_remote=True))"` | Ollama daemon not running on host port `11434`, or `OLLAMA_HOST` unreachable from container (`host.docker.internal`). Start Ollama or update `OLLAMA_HOST`. |
| `devops_ai_provider_health_status{provider="gemini"}` is `0.0` | `docker compose exec -T devops-ai devops-ai provider check --provider gemini` | `GOOGLE_API_KEY` is missing or still a placeholder (`is_placeholder_api_key()` skips network checks cleanly). |
| Prometheus target `devops-ai` is `DOWN` | Check `http://127.0.0.1:9091/api/v1/targets` | `devops-ai-metrics` is stopped/unhealthy or Prometheus DNS/port mismatch (`devops-ai:9090`). Inspect `docker compose ps` or `kubectl get endpoints -n devops-ai`. |
| Grafana returns HTTP `401` on `/api/*` | Inspect `grafana` container logs (`docker compose logs --tail=30 grafana`) | Preserved `grafana_data` volume contains previously rotated admin password differing from `.env` defaults (`GRAFANA_ADMIN_PASSWORD` only initializes on fresh DB). |

## 2. Debugging Slow or Blocked Probes

Background probe threads (`devops-ai-probe-docker_probe`, `devops-ai-probe-k8s_probe`, `devops-ai-probe-provider_probe`) enforce strict timeouts (`min(HEALTH_CHECK_TIMEOUT_SECONDS, 5.0)`). Persistent failures trigger exponential backoff without blocking `/metrics` scrapes or `/healthz`:

```bash
docker compose logs --tail=50 devops-ai | grep -E "backoff|timeout|probe"
```

## 3. Security & Credential Management

### Never Store Live Secrets in Git or ConfigMaps
- Keep real `GOOGLE_API_KEY` values out of `k8s/base/configmap.yaml`, `k8s/base/secret.example.yaml`, and committed `.env.*` files.
- Rotate `GOOGLE_API_KEY` in Docker Compose by updating `.env` and recreating `devops-ai`:
  ```bash
  docker compose up -d devops-ai
  ```
- Rotate `GOOGLE_API_KEY` in Kubernetes and restart the Pod so the new Secret value takes effect:
  ```bash
  kubectl --context <target-context> create secret generic devops-ai-secrets \
    --namespace devops-ai \
    --from-literal=GOOGLE_API_KEY="<new-key>" \
    --dry-run=client -o yaml | kubectl --context <target-context> apply -f -
  kubectl --context <target-context> rollout restart deployment/devops-ai -n devops-ai
  ```

### Network & Container Hardening Boundaries
1. **No Unauthenticated Public Exposure:** Default Compose binds to `127.0.0.1` and Kubernetes uses `ClusterIP`. `/metrics`, Prometheus (`9091`), and Grafana (`3000`) do not enforce authentication at the metrics server/Prometheus layer; always front them with TLS and authentication if exposed beyond localhost/port-forward.
2. **Non-Root & Read-Only Filesystem:** Container image executes as UID/GID `10001`; Kubernetes manifests enforce `readOnlyRootFilesystem: true`, `allowPrivilegeEscalation: false`, `drop: ["ALL"]`, `seccompProfile: RuntimeDefault`, and `automountServiceAccountToken: false`.
3. **Embedded ChromaDB Residual Risk Boundary:** As documented in [README.md](../../README.md#upstream-dependency-security-advisories--documented-residual-risk), ChromaDB is used strictly in embedded local-file mode (`PersistentClient`), never exposed as a multi-tenant network HTTP server.
4. **Kubernetes Read-Only Monitoring Opt-In:** Keep `automountServiceAccountToken: false` unless explicitly enabling namespace-scoped pod/service/deployment inspection via [serviceaccount-rbac.yaml](../../k8s/base/serviceaccount-rbac.yaml).
