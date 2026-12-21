# Runbook: Operations, Spool Maintenance, Backup & Recovery

## 1. Controlled Service Restart & Recovery

### Docker Compose

```bash
docker compose restart devops-ai
docker compose ps devops-ai
```

Confirm after restart:
1. Container reaches `healthy` (`devops-ai health check`).
2. `http://127.0.0.1:9090/readyz` returns HTTP `200`.
3. Counters and histograms persisted in `/app/data/metrics_spool` continue reporting on `/metrics` without resetting to zero.

### Kubernetes

```bash
kubectl --context <target-context> rollout restart deployment/devops-ai -n devops-ai
kubectl --context <target-context> rollout status deployment/devops-ai -n devops-ai
```

## 2. Multiprocess Metrics Spool Maintenance (`compact_multiprocess_files`)

During normal runtime, every process writes lock-free `.db` mmap files into `/app/data/metrics_spool` using `<hostname>-<8hex_nonce>-<pid>`. Automatic compaction during `MetricsServer` background polling is **disabled** to avoid unlinking or renaming files while external CLI writers or `MultiProcessCollector` scrapes hold open mmap descriptors.

> [!CAUTION]
> `compact_multiprocess_files()` is an **offline-only maintenance utility**. Run it ONLY after stopping `MetricsServer` and ensuring no CLI commands are writing metrics or scraping `/metrics`.

### Docker Compose Offline Compaction Procedure

1. Verify no background `devops-ai` jobs or Compose containers are active:
   ```bash
   docker compose stop devops-ai prometheus
   ```
2. Run offline compaction inside a temporary container attached to `ai-assisted-devops_devops_ai_data`:
   ```bash
   docker compose run --rm --no-deps --entrypoint python devops-ai -c \
     "from devops_ai.observability.metrics import compact_multiprocess_files; print('Compacted files:', compact_multiprocess_files(min_age_seconds=0))"
   ```
3. Restart the stack:
   ```bash
   docker compose up -d
   ```

### Kubernetes Offline Compaction Procedure

1. Scale the single-replica Deployment to `0` and wait for Pod termination:
   ```bash
   kubectl --context <target-context> scale deployment/devops-ai -n devops-ai --replicas=0
   kubectl --context <target-context> wait --for=delete pod -l app.kubernetes.io/name=devops-ai -n devops-ai --timeout=60s
   ```
2. Run a one-off maintenance Job/Pod mounting `devops-ai-data-pvc` at `/app/data` to execute `compact_multiprocess_files(min_age_seconds=0)`, then scale back to `replicas=1` (`kubectl scale ... --replicas=1`).

## 3. Backup & Restore Procedures

DevOps AI does not bundle an automated backup scheduler; operators are responsible for scheduling snapshots against quiescent storage volumes.

### Backing Up Docker Named Volumes (Stop Writers First)

DevOps AI does **not** include an automated backup scheduler (`Not implemented`). Operators must schedule backups against quiescent volumes (`Recommended future procedure`).

Persistent volumes across the full production stack:
- `devops_ai_api_state` (`/app/.devops_ai`): SQLite dashboard database (`dashboard.db`) and incidents.
- `devops_ai_api_data` (`/app/data`): FinOps & RAG vector store data.
- `devops_ai_data` (`/app/data`) & `devops_ai_incidents` (`/app/.devops_ai/incidents`): Observability metrics spool and standalone incidents.
- `caddy_data` (`/data`) & `caddy_config` (`/config`): Let's Encrypt TLS certificates, account keys, and Caddy state (**critical to preserve**).
- `prometheus_data`, `grafana_data`, `alertmanager_data`: Monitoring TSDB, dashboards/users, and Alertmanager silences.

Recommended frequency & retention: daily encrypted archives (`gpg` / KMS-encrypted, `0600` permissions, 30-day retention) for `devops_ai_api_state`, `devops_ai_api_data`, `caddy_data`, and `caddy_config`; weekly for monitoring volumes.

To guarantee consistent SQLite (`dashboard.db`, `vector_store`), JSON (`incidents`), and Caddy certificate backups, stop active writers before archiving:

```bash
docker compose -f docker-compose.yml -f docker-compose.fullstack.yml -f docker-compose.monitoring-bridge.yml -f docker-compose.tls.yml stop caddy api frontend devops-ai prometheus grafana

docker run --rm \
  -v ai-assisted-devops-fullstack_devops_ai_api_state:/source:ro \
  -v "${PWD}/backups:/backup" \
  alpine:3.20 tar czf /backup/devops_ai_api_state.tar.gz -C /source .

docker run --rm \
  -v ai-assisted-devops-fullstack_devops_ai_api_data:/source:ro \
  -v "${PWD}/backups:/backup" \
  alpine:3.20 tar czf /backup/devops_ai_api_data.tar.gz -C /source .

docker run --rm \
  -v ai-assisted-devops-fullstack_caddy_data:/source:ro \
  -v "${PWD}/backups:/backup" \
  alpine:3.20 tar czf /backup/caddy_data.tar.gz -C /source .

docker run --rm \
  -v ai-assisted-devops_devops_ai_data:/source:ro \
  -v "${PWD}/backups:/backup" \
  alpine:3.20 tar czf /backup/devops_ai_data.tar.gz -C /source .

docker run --rm \
  -v ai-assisted-devops_devops_ai_incidents:/source:ro \
  -v "${PWD}/backups:/backup" \
  alpine:3.20 tar czf /backup/devops_ai_incidents.tar.gz -C /source .

docker compose -f docker-compose.yml -f docker-compose.fullstack.yml -f docker-compose.monitoring-bridge.yml -f docker-compose.tls.yml start caddy api frontend devops-ai prometheus grafana
```

> **Restore Order & Verification:** Restore `caddy_data` / `caddy_config` and `devops_ai_api_state` / `devops_ai_api_data` **before** starting containers (`up -d`). After host/disk failure recovery, verify `api` `/api/v1/health`, `caddy` HTTPS handshake, and dashboard login before reopening public traffic.

### Restoring Docker Named Volumes

Stop containers cleanly (do **not** pass `-v` unless replacing an intentionally wiped environment), extract backup archives preserving `10001:10001` ownership, and start the stack:

```bash
docker compose stop devops-ai
docker run --rm \
  -v ai-assisted-devops_devops_ai_data:/target \
  -v "${PWD}/backups:/backup:ro" \
  alpine:3.20 sh -c "tar xzf /backup/devops_ai_data.tar.gz -C /target && chown -R 10001:10001 /target"
docker compose start devops-ai
```

### Kubernetes PVC Backup Strategy

Use your cluster storage provider's `VolumeSnapshot` CRD (if supported by your CSI driver) or a quiescent maintenance Pod after scaling `deployment/devops-ai` to `0` replicas so RWO volumes detach cleanly. Verify restored file ownership matches UID/GID `10001`.

## 4. Application Rollback

### Docker Compose

Pin `DEVOPS_AI_IMAGE` in `.env` or environment to the previous known-good GHCR commit SHA or version tag and recreate the service:

```bash
export DEVOPS_AI_IMAGE=ghcr.io/rahul-reddy9/ai-assisted-devops:sha-<previous-sha>
docker compose up -d devops-ai
```

### Kubernetes

```bash
kubectl --context <target-context> rollout undo deployment/devops-ai -n devops-ai
kubectl --context <target-context> rollout status deployment/devops-ai -n devops-ai
```
