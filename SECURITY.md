# Security Policy

## Supported Versions

Active security updates, dependency audits, and container image rebuilds target the default `main` branch and the latest semantic version release (`v*`) published to GitHub Container Registry (GHCR).

| Version / Branch | Support Status | Notes |
|---|---|---|
| `main` (`0.1.0` development line) | Supported | Continuous CI audit (`ci.yml`) and hardened GHCR builds (`publish.yml`) |
| Latest `v*` container release tag | Supported | Receives upstream security fixes via release builds |
| Older snapshots / tags | Unsupported | Upgrade to the latest commit or release digest |

---

## Reporting a Vulnerability

### Private Vulnerability Reporting (Preferred)

Please **do not** disclose security vulnerabilities in public GitHub issues, pull requests, or discussions prior to coordinated remediation.

Report vulnerabilities privately through GitHub's built-in **Security Advisories** workflow:

1. Navigate to the repository's **Security > Advisories** tab on GitHub, or open a draft advisory directly at:
   `https://github.com/Rahul-Reddy9/ai-assisted-devops/security/advisories/new`
2. Provide the details listed below so maintainers can reproduce and assess severity promptly.

*(Note: No separate external security email alias is published for this repository; GitHub Private Vulnerability Reporting / Security Advisories is the canonical reporting channel.)*

### What to Include in a Report

To accelerate triage, please include as much of the following as possible:

- **Affected component:** File path, CLI subcommand, HTTP endpoint (`/metrics`, `/healthz`, `/readyz`), workflow, or Kubernetes manifest.
- **Version / digest:** Git commit hash, Python package version, or GHCR image digest (`sha256:...`).
- **Reproduction steps:** Minimal proof-of-concept inputs, configuration settings, or request sequences (never submit live production secrets).
- **Potential impact:** Confidentiality, integrity, availability, or privilege-escalation consequences.
- **Environment context:** Python version, OS, Docker/Kubernetes runtime details, or CNI plugin where applicable.
- **Suggested mitigation (optional):** Any candidate patch ideas or configuration workarounds.

### Responsible Disclosure Guidelines

- Allow reasonable time for triage, fix development, and release verification before public disclosure.
- Coordinate advisory publication timing directly within the GitHub Security Advisory thread.
- Avoid testing against infrastructure you do not own or intentionally disrupting shared CI/registry services.

---

## Dependency Security & Vulnerability Management

- **Automated Dependency Auditing ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)):**
  - Every push/PR to `main` runs `pip-audit --progress-spinner off` in the `security` job on Python `3.11` with `"setuptools>=84.1.0"` and `pip install -e ".[observability]"` to match the production container dependency surface (`prometheus-client`, `psutil`, `kubernetes`, plus core dependencies).
- **Narrowly Scoped Upstream Residual Risk (`chromadb`):**
  - Four upstream ChromaDB server advisories (`PYSEC-2026-311` / `CVE-2026-45829`, `PYSEC-2026-3813` / `CVE-2026-45830`, `PYSEC-2026-3814` / `CVE-2026-45833`, `PYSEC-2026-3815` / `CVE-2026-45831`) currently lack fixed upstream PyPI releases (`last_affected: 1.5.9`).
  - DevOps AI uses ChromaDB strictly as an in-process embedded local file store (`PersistentClient`) and does **not** run or expose the standalone ChromaDB HTTP server.
  - Both `pip-audit` in `ci.yml` and the pre-push Trivy `CRITICAL` gate in `publish.yml` exclude **only** those four advisories (via narrow `.trivyignore.chromadb` generated per run and removed with `if: always()`). Any vulnerability in any other package fails CI/publishing.
- **Container Vulnerability Scanning ([`.github/workflows/publish.yml`](.github/workflows/publish.yml)):**
  - Before logging into GHCR or pushing images, `aquasecurity/trivy-action` scans the locally built image (`devops-ai:trivy-scan`) with `ignore-unfixed: false`:
    1. Logs a full `HIGH,CRITICAL` table (`exit-code: "0"`) so all findings remain visible in workflow logs.
    2. Fails the workflow (`exit-code: "1"`) on any confirmed `CRITICAL` finding outside the four documented ChromaDB exceptions.

---

## Supply-Chain & Container Image Verification

### Hardened Pipeline Controls

- **Pinned Base Image ([`Dockerfile`](Dockerfile)):** Both `builder` and `runtime` stages pin `python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34` (multi-arch OCI index covering `linux/amd64` and `linux/arm64/v8`).
- **Immutable GitHub Actions References:** All third-party actions in `.github/workflows/ci.yml` and `.github/workflows/publish.yml` are pinned to verified full 40-character Git commit SHAs.
- **Release Publishing Safety:** `publish.yml` configures `concurrency.cancel-in-progress: false` so active `main` and version-tag (`v*`) releases are not aborted mid-publish.

### Verifying Published GHCR Image Digests

Production images are published to `ghcr.io/rahul-reddy9/ai-assisted-devops`. Rather than trusting mutable `:latest` tags in production, inspect and pin the immutable SHA-256 digest:

```bash
# Inspect manifest list, platform digests, and attestation descriptors
docker buildx imagetools inspect ghcr.io/rahul-reddy9/ai-assisted-devops:<tag>

# Inspect raw OCI index JSON (including attached BuildKit SBOM/provenance descriptors)
docker buildx imagetools inspect --raw ghcr.io/rahul-reddy9/ai-assisted-devops:<tag>

# Pull and run by immutable digest
docker pull ghcr.io/rahul-reddy9/ai-assisted-devops@sha256:<digest>
```

### SBOM & Build Provenance Attestation Verification

1. **BuildKit SBOM & Provenance (Unsigned OCI Index Attachments):**
   `docker/build-push-action` runs with `sbom: true` and `provenance: mode=max`, attaching BuildKit SPDX SBOMs and build metadata within the OCI image index pushed to GHCR (inspectable via `docker buildx imagetools inspect --raw`).
2. **GitHub Artifact Attestations (OIDC-Signed SLSA Provenance):**
   After pushing the OCI index, `publish.yml` invokes `actions/attest-build-provenance` with `id-token: write`, `attestations: write`, and `push-to-registry: true` to cryptographically sign a SLSA build provenance attestation using ephemeral GitHub Actions Sigstore OIDC credentials and store it in GitHub / GHCR.

Verify the GitHub OIDC-signed build provenance attestation using GitHub CLI (`gh`):

```bash
gh attestation verify \
  oci://ghcr.io/rahul-reddy9/ai-assisted-devops@sha256:<digest> \
  --owner Rahul-Reddy9
```

### GitHub OIDC Attestations vs. Cosign Image Signatures

| Capability | Status in This Repository | Scope & Verification |
|---|---|---|
| **GitHub OIDC SLSA Build Provenance Attestation** | **Implemented** (`actions/attest-build-provenance` in `publish.yml`) | Cryptographically binds the pushed GHCR image digest (`sha256:...`) to the originating `Rahul-Reddy9/ai-assisted-devops` GitHub Actions workflow run; verified via `gh attestation verify`. |
| **BuildKit In-Toto SBOM & Provenance** | **Implemented** (`sbom: true`, `provenance: mode=max`) | Embedded as OCI index descriptors alongside the image manifests; unsigned metadata inspectable via `docker buildx imagetools inspect --raw`. |
| **Cosign Container Manifest Signatures** | **Not Implemented** (Optional Future Enhancement) | Dedicated `cosign sign` signatures over image manifests (and Kubernetes admission enforcement such as Kyverno or Sigstore Policy Controller) are **not** currently configured. Do not assume `cosign verify` succeeds against published images unless enabled in a future release. |

---

## Runtime, Secret & Kubernetes Security Considerations

### Non-Root Container Execution & Application Controls

- **Container User & Filesystem:** The runtime container executes as non-root `devopsai` (`UID:GID 10001:10001`). Kubernetes deployments enforce `runAsNonRoot: true`, `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities.drop: ["ALL"]`, `seccompProfile: RuntimeDefault`, and a dedicated writable `/tmp` `emptyDir` (`64Mi`).
- **HTTP Observability Hardening ([`src/devops_ai/observability/server.py`](src/devops_ai/observability/server.py)):** Enforces `10.0s` client socket timeouts, `block_on_close = False`, bounded request concurrency (`max_concurrent_requests = 32` with fast HTTP `503` + `Retry-After: 1`), `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, and sanitized JSON `500` responses.
- **Credential Redaction & URL Validation:** `/readyz` ([`health.py`](src/devops_ai/observability/health.py)) and structured logging ([`logging.py`](src/devops_ai/core/logging.py)) redact embedded URL userinfo, query parameters, fragments, Bearer tokens, and Gemini API keys (`AIza...`). `Settings` and Ollama constructors (`OllamaProvider`, `OllamaEmbeddingProvider`) accept strictly `http://` and `https://` URLs with valid hostnames and ports.
- **Secret Management:** Never commit `.env`, API keys, or live Secret manifests. Create runtime Kubernetes Secrets imperatively (`kubectl create secret`), treating [`k8s/base/secret.example.yaml`](k8s/base/secret.example.yaml) as a non-applied reference only. Optional monitoring Secret `devops-ai-grafana-secrets` (`GRAFANA_ADMIN_USER`, `GRAFANA_ADMIN_PASSWORD`) is intentionally mandatory in [`k8s/base/monitoring/grafana.yaml`](k8s/base/monitoring/grafana.yaml) (`CreateContainerConfigError` if omitted).

### Kubernetes NetworkPolicy & CNI Enforcement

- [`k8s/base/networkpolicy.yaml`](k8s/base/networkpolicy.yaml) enforces `networking.k8s.io/v1` ingress/egress controls for `devops-ai` Pods:
  - **Ingress (TCP `9090` only):** Permits same-namespace `app.kubernetes.io/name: prometheus` pods and namespaces labeled `kubernetes.io/metadata.name: monitoring` (all pods inside `monitoring` unless tightened per cluster).
  - **Egress:** Permits cluster DNS in `kube-system` (`53/UDP` & `53/TCP`), HTTPS (`443/TCP`, excluding cloud metadata IP `169.254.169.254/32`), and Ollama (`11434/TCP`, excluding `169.254.169.254/32` while preserving `host.docker.internal` / private LAN access).
  - **Kubernetes API Access:** Disabled by default (`automountServiceAccountToken: false` in [`serviceaccount-rbac.yaml`](k8s/base/serviceaccount-rbac.yaml) and [`deployment.yaml`](k8s/base/deployment.yaml)). Enabling optional `K8sMonitor` requires adding an explicit API-server egress rule.
- **CNI Enforcement Caveat:** `NetworkPolicy` objects are enforced only when the cluster CNI supports `networking.k8s.io/v1` (e.g., Calico, Cilium). Clusters using non-enforcing CNIs (such as default `kindnet`) ignore `NetworkPolicy` rules; validate enforcement on your target cluster CNI.
- **Internal Exposure Only:** Default Docker Compose binds to `127.0.0.1` and Kubernetes manifests expose `ClusterIP` Services with zero `Ingress`. Front `/metrics`, Prometheus, or Grafana with TLS and authentication before exposing beyond loopback or `kubectl port-forward`.

See [`docs/runbooks/deployment-kubernetes.md`](docs/runbooks/deployment-kubernetes.md) and [`docs/runbooks/troubleshooting-and-security.md`](docs/runbooks/troubleshooting-and-security.md) for step-by-step operational procedures.
