# DevOps AI — Production Operations Runbooks

Operational procedures for deploying, monitoring, maintaining, and troubleshooting DevOps AI in Docker Compose and single-replica Kubernetes environments.

## Runbook Index

| Runbook | Scope |
|---|---|
| [deployment-docker-compose.md](deployment-docker-compose.md) | Installation, `.env` setup, Docker image build, Compose stack startup, health checks, and log inspection |
| [production-tls-and-networking.md](production-tls-and-networking.md) | Production TLS architecture, prerequisites checklist, Caddy/Nginx forwarding, certificate lifecycle, security hardening, and readiness matrix |
| [deployment-kubernetes.md](deployment-kubernetes.md) | Kustomize manifests, local validation, `ClusterIP` monitoring, probes, rolling updates, and single-replica constraints |
| [operations-backup-recovery.md](operations-backup-recovery.md) | Service restarts, offline multiprocess spool compaction (`compact_multiprocess_files`), volume/PVC backup and restore, and rollbacks |
| [troubleshooting-and-security.md](troubleshooting-and-security.md) | Health/readiness triage, probe backoff diagnostics, credential rotation, network isolation, and documented security limitations |
| [../api-incidents.md](../api-incidents.md) | Incident Management REST API (`/api/v1/incidents`) reference, RBAC matrix, lifecycle transitions, pagination, and local testing |

## Service Endpoints & Telemetry Quick Reference

| Signal / Endpoint | Port | Purpose | Expected Healthy State |
|---|---|---|---|
| `/healthz` (or `/livez`) | `9090` | Process liveness (`evaluate_liveness()`) | HTTP `200`, `"status": "healthy"` |
| `/readyz` | `9090` | Writable `/tmp`, `psutil` memory (`>= 50MB`), provider check | HTTP `200`, `"status": "ready"` (`503` on storage failure) |
| `/metrics` | `9090` | Prometheus exposition (`MultiProcessCollector` or single-process) | HTTP `200`, `devops_ai_*` metrics |
| Prometheus UI / API | `9091` (Compose) / `9090` (K8s) | Time-series scrape of `devops-ai:9090/metrics` | Target `devops-ai` state `up` |
| Grafana UI | `3000` | Dashboards (`DevOps AI — Observability & Telemetry`) | `/api/health` returns `"database": "ok"` |

## Critical Architectural Boundaries
1. **Single-Replica Stateful Limit:** `devops-ai` stores embedded ChromaDB vectors (`/app/data/vector_store`) and local `fcntl.flock` incident files (`/app/.devops_ai/incidents`). Always deploy with `replicas: 1` and `Recreate` strategy.
2. **Offline-Only Spool Compaction:** Never run `compact_multiprocess_files()` while `MetricsServer` or CLI metric writers are running.
3. **Zero Public Exposure by Default:** Compose binds to `127.0.0.1` and Kubernetes manifests use `ClusterIP` Services only. Place an authenticating TLS reverse proxy or Ingress controller in front before exposing externally.
