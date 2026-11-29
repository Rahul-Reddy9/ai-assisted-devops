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
- [k8s/base/networkpolicy.yaml](../../k8s/base/networkpolicy.yaml): Scoped `NetworkPolicy` isolating `devops-ai` ingress (TCP `9090` from Prometheus) and egress (DNS `53`, HTTPS `443` excluding `169.254.169.254/32`, Ollama `11434`)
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

### Ollama Endpoint Configuration

- [k8s/base/configmap.yaml](../../k8s/base/configmap.yaml) defaults `OLLAMA_HOST` to `http://host.docker.internal:11434`, which works for Docker Desktop Kubernetes where `host.docker.internal` resolves cleanly.
- Standard multi-node Kubernetes clusters (`kind`, `minikube`, EKS/GKE/AKS) require overriding `OLLAMA_HOST` with an environment-appropriate reachable endpoint (for example an in-cluster Ollama `ClusterIP` Service URL).
- Ensure the configured Ollama endpoint is reachable from the `devops-ai` Pod on TCP port `11434`, which is permitted by `NetworkPolicy` egress (adjust the policy if using a custom non-`11434` port).

### NetworkPolicy Scope & CNI Enforcement

[k8s/base/networkpolicy.yaml](../../k8s/base/networkpolicy.yaml) defines standard `networking.k8s.io/v1` ingress/egress controls for the `devops-ai` Pod:
- **Ingress:** Allows TCP `9090` only from `app.kubernetes.io/name: prometheus` pods in namespace `devops-ai` and from namespaces labeled `kubernetes.io/metadata.name: monitoring`.
- **Egress:** Allows cluster DNS (`kube-system`, UDP/TCP `53`), HTTPS (`443/TCP`, excluding cloud metadata IP `169.254.169.254/32`), and Ollama (`11434/TCP`, excluding `169.254.169.254/32` while preserving private IP and `host.docker.internal` connectivity).
- **CNI Enforcement:** `NetworkPolicy` enforcement depends on the cluster's CNI plugin (for example Calico or Cilium enforce policies; default `kindnet` does not enforce NetworkPolicies). This policy has been validated offline with Kustomize, not on a live CNI cluster.
- **Optional `K8sMonitor` Egress:** Kubernetes API-server egress is not enabled by default (`automountServiceAccountToken: false`). If enabling in-cluster Kubernetes monitoring, add an explicit egress rule allowing your cluster's Kubernetes API server endpoint alongside setting `automountServiceAccountToken: true`.

## 5. Optional In-Cluster Prometheus & Grafana

If the target cluster does not already provide Prometheus/Grafana, create the **mandatory** Grafana admin Secret (`devops-ai-grafana-secrets` requiring keys `GRAFANA_ADMIN_USER` and `GRAFANA_ADMIN_PASSWORD`) **before** applying `grafana.yaml`. Because these keys are intentionally required (`optional` is not set), Grafana will remain in **`CreateContainerConfigError`** if `devops-ai-grafana-secrets` does not exist (see [k8s/base/secret.example.yaml](../../k8s/base/secret.example.yaml)):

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

## 7. Production Image Pinning, Rolling Updates & Rollback

While `k8s/base/deployment.yaml` defaults to `ghcr.io/rahul-reddy9/ai-assisted-devops:latest` for development convenience, production deployments should pin an immutable release tag (`vX.Y.Z`) or SHA-256 image digest (`@sha256:<digest>`).

Inspect the published GHCR manifest digest using Docker Buildx before pinning an overlay:

```bash
docker buildx imagetools inspect ghcr.io/rahul-reddy9/ai-assisted-devops:<tag>
```

Update the image tag or digest via a Kustomize `images:` override (for example `newTag` or `digest: sha256:<digest>`) or `kubectl set image`, then verify rollout status:

```bash
kubectl --context <target-local-context> rollout history deployment/devops-ai -n devops-ai
kubectl --context <target-local-context> rollout undo deployment/devops-ai -n devops-ai
kubectl --context <target-local-context> rollout status deployment/devops-ai -n devops-ai
```
