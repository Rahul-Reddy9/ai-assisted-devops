# Runbook: Kubernetes Deployment (Kustomize)

## 1. Architecture & Manifest Layout

Kubernetes deployment uses Kustomize (`k8s/base` and `k8s/overlays/local`) targeting namespace `devops-ai`:

- [k8s/base/namespace.yaml](../../k8s/base/namespace.yaml): Namespace `devops-ai`
- [k8s/base/configmap.yaml](../../k8s/base/configmap.yaml): Non-sensitive environment defaults (`PROMETHEUS_MULTIPROC_DIR=/app/data/metrics_spool`, `LOG_FORMAT=json`, `HOME=/tmp`)
- [k8s/base/secret.example.yaml](../../k8s/base/secret.example.yaml): Secret template reference (not applied automatically by `kustomization.yaml`)
- [k8s/base/serviceaccount-rbac.yaml](../../k8s/base/serviceaccount-rbac.yaml): Dedicated `ServiceAccount` (`automountServiceAccountToken: false` by default) and namespace-scoped read-only `Role`/`RoleBinding`
- [k8s/base/pvc.yaml](../../k8s/base/pvc.yaml): `ReadWriteOnce` PVCs (`devops-ai-data-pvc` at `/app/data`, `devops-ai-incidents-pvc` at `/app/.devops_ai/incidents`)
- [k8s/base/deployment.yaml](../../k8s/base/deployment.yaml): Single-replica `Recreate` Deployment, UID/GID `10001`, read-only root filesystem, `/tmp` `emptyDir`, HTTP `startupProbe`, `readinessProbe`, and `livenessProbe`
- [k8s/base/service.yaml](../../k8s/base/service.yaml): Internal `ClusterIP` Service (`devops-ai:9090`) with `prometheus.io/scrape` annotations
- [k8s/base/monitoring/](../../k8s/base/monitoring/): Optional standalone `ClusterIP` Prometheus and Grafana manifests

## 2. Single-Replica & Storage Constraint

> [!IMPORTANT]
> Always keep `spec.replicas: 1` and `spec.strategy.type: Recreate` in `k8s/base/deployment.yaml`.

Reasons:
1. Embedded ChromaDB (`PersistentClient` SQLite/HNSW in `/app/data/vector_store`) does not support multi-pod concurrent writes.
2. The incident store (`/app/.devops_ai/incidents`) relies on local OS advisory locking (`fcntl.flock`), which does not coordinate across separate pods or nodes.
3. Both PVCs use `ReadWriteOnce` (`RWO`), which cannot be mounted read-write across multiple nodes simultaneously during `RollingUpdate`.

During a rollout or pod restart, Kubernetes terminates the old Pod before starting the replacement Pod, preserving `/app/data/metrics_spool`, `/app/data/vector_store`, and `/app/.devops_ai/incidents`.

## 3. Offline Manifest Verification

Always verify rendered manifests locally before touching any cluster:

```bash
kubectl kustomize k8s/base
kubectl kustomize k8s/overlays/local
```

Verify your active `kubectl` context before running any cluster command so you never deploy unintentionally to a shared or cloud cluster:

```bash
kubectl config current-context
```

## 4. Deploying Safely (Explicit Context Required)

### Create Optional LLM Secret (Only if Using Gemini)

```bash
kubectl --context <target-local-context> create namespace devops-ai --dry-run=client -o yaml | kubectl --context <target-local-context> apply -f -
kubectl --context <target-local-context> create secret generic devops-ai-secrets \
  --namespace devops-ai \
  --from-literal=GOOGLE_API_KEY="<your-key>"
```

### Apply Base (GHCR) or Local Overlay (`devops-ai:local`)

```bash
# Local image overlay (kind / minikube / Docker Desktop Kubernetes):
kubectl --context <target-local-context> apply -k k8s/overlays/local

# Production GHCR base:
kubectl --context <target-local-context> apply -k k8s/base

kubectl --context <target-local-context> rollout status deployment/devops-ai -n devops-ai
```

## 5. Optional In-Cluster Prometheus & Grafana

If the target cluster does not already provide Prometheus/Grafana:

```bash
kubectl --context <target-local-context> create secret generic devops-ai-grafana-secrets \
  --namespace devops-ai \
  --from-literal=GRAFANA_ADMIN_USER="admin" \
  --from-literal=GRAFANA_ADMIN_PASSWORD="<strong-password>"

kubectl --context <target-local-context> create configmap devops-ai-grafana-dashboard \
  --namespace devops-ai \
  --from-file=grafana/dashboards/devops_ai_overview.json

kubectl --context <target-local-context> apply -f k8s/base/monitoring/prometheus.yaml
kubectl --context <target-local-context> apply -f k8s/base/monitoring/grafana.yaml
```

*Note:* All Services remain `ClusterIP` only. Access endpoints safely over temporary loopback port-forwards:

```bash
kubectl --context <target-local-context> port-forward -n devops-ai svc/devops-ai 9090:9090
kubectl --context <target-local-context> port-forward -n devops-ai svc/prometheus 9091:9090
kubectl --context <target-local-context> port-forward -n devops-ai svc/grafana 3000:3000
```

## 6. Health Verification & Log Inspection

```bash
kubectl --context <target-local-context> get pods,pvc,svc -n devops-ai
kubectl --context <target-local-context> logs -n devops-ai deployment/devops-ai -f
```

## 7. Rolling Updates & Rollback

Update the image tag via Kustomize `images:` override or `kubectl set image`, then verify rollout status:

```bash
kubectl --context <target-local-context> rollout history deployment/devops-ai -n devops-ai
kubectl --context <target-local-context> rollout undo deployment/devops-ai -n devops-ai
kubectl --context <target-local-context> rollout status deployment/devops-ai -n devops-ai
```
