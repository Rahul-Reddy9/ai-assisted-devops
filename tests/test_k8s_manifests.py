# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Structural, security, and Kustomize tests for Kubernetes manifests."""

from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
K8S_ROOT = REPO_ROOT / "k8s"
K8S_BASE = K8S_ROOT / "base"
K8S_LOCAL = K8S_ROOT / "overlays" / "local"


def _load_yaml_docs(path: Path) -> list[dict[str, Any]]:
    docs = [doc for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc is not None]
    assert docs, f"Expected at least one YAML document in {path}"
    return docs


def test_k8s_directory_structure_and_yaml_parsing():
    """Verify required Kustomize files exist and parse cleanly as valid YAML."""
    required_files = [
        K8S_BASE / "kustomization.yaml",
        K8S_BASE / "namespace.yaml",
        K8S_BASE / "configmap.yaml",
        K8S_BASE / "secret.example.yaml",
        K8S_BASE / "serviceaccount-rbac.yaml",
        K8S_BASE / "pvc.yaml",
        K8S_BASE / "deployment.yaml",
        K8S_BASE / "service.yaml",
        K8S_BASE / "networkpolicy.yaml",
        K8S_BASE / "monitoring" / "prometheus.yaml",
        K8S_BASE / "monitoring" / "grafana.yaml",
        K8S_LOCAL / "kustomization.yaml",
    ]
    for manifest in required_files:
        assert manifest.is_file(), f"Missing required manifest: {manifest}"
        docs = _load_yaml_docs(manifest)
        for doc in docs:
            assert isinstance(doc, dict), f"Document in {manifest} must be a mapping"


def test_kustomization_resources_and_local_overlay():
    """Verify base and local overlay kustomization resources and image overrides."""
    base_k = _load_yaml_docs(K8S_BASE / "kustomization.yaml")[0]
    assert base_k["kind"] == "Kustomization"
    assert base_k["namespace"] == "devops-ai"
    expected_resources = {
        "namespace.yaml",
        "serviceaccount-rbac.yaml",
        "configmap.yaml",
        "pvc.yaml",
        "deployment.yaml",
        "service.yaml",
        "networkpolicy.yaml",
    }
    assert expected_resources.issubset(set(base_k["resources"]))
    assert "secret.example.yaml" not in base_k["resources"]

    local_k = _load_yaml_docs(K8S_LOCAL / "kustomization.yaml")[0]
    assert local_k["kind"] == "Kustomization"
    assert "../../base" in local_k["resources"]
    images = {img["name"]: img for img in local_k["images"]}
    ghcr_img = images["ghcr.io/rahul-reddy9/ai-assisted-devops"]
    assert ghcr_img["newName"] == "devops-ai"
    assert ghcr_img["newTag"] == "local"


def test_deployment_single_replica_security_probes_and_mounts():
    """Verify single-replica Recreate constraint, hardened securityContext, probes, and mounts."""
    dep = _load_yaml_docs(K8S_BASE / "deployment.yaml")[0]
    assert dep["kind"] == "Deployment"
    assert dep["metadata"]["namespace"] == "devops-ai"

    spec = dep["spec"]
    assert spec["replicas"] == 1
    assert spec["strategy"]["type"] == "Recreate"

    pod_spec = spec["template"]["spec"]
    assert pod_spec["serviceAccountName"] == "devops-ai"
    assert pod_spec["automountServiceAccountToken"] is False

    pod_sc = pod_spec["securityContext"]
    assert pod_sc["runAsNonRoot"] is True
    assert pod_sc["runAsUser"] == 10001
    assert pod_sc["runAsGroup"] == 10001
    assert pod_sc["fsGroup"] == 10001
    assert pod_sc["seccompProfile"]["type"] == "RuntimeDefault"

    container = pod_spec["containers"][0]
    assert container["image"] == "ghcr.io/rahul-reddy9/ai-assisted-devops:latest"
    assert container["imagePullPolicy"] == "Always"

    c_sc = container["securityContext"]
    assert c_sc["allowPrivilegeEscalation"] is False
    assert c_sc["readOnlyRootFilesystem"] is True
    assert c_sc["runAsNonRoot"] is True
    assert c_sc["runAsUser"] == 10001
    assert c_sc["runAsGroup"] == 10001
    assert "ALL" in c_sc["capabilities"]["drop"]

    # Probes use HTTP endpoints cleanly
    assert container["startupProbe"]["httpGet"]["path"] == "/healthz"
    assert container["readinessProbe"]["httpGet"]["path"] == "/readyz"
    assert container["livenessProbe"]["httpGet"]["path"] == "/healthz"

    # Resource bounds
    assert "cpu" in container["resources"]["requests"]
    assert "memory" in container["resources"]["requests"]
    assert "cpu" in container["resources"]["limits"]
    assert "memory" in container["resources"]["limits"]

    # Secret reference is optional SecretKeyRef (not literal credential)
    env_by_name = {item["name"]: item for item in container["env"]}
    api_secret = env_by_name["GOOGLE_API_KEY"]["valueFrom"]["secretKeyRef"]
    assert api_secret["name"] == "devops-ai-secrets"
    assert api_secret["optional"] is True

    # Volume mounts cover persistent data, incidents, and writable /tmp for /readyz
    mounts = {m["mountPath"]: m["name"] for m in container["volumeMounts"]}
    volumes = {v["name"]: v for v in pod_spec["volumes"]}
    assert "/app/data" in mounts
    assert "/app/.devops_ai/incidents" in mounts
    assert "/tmp" in mounts
    assert "persistentVolumeClaim" in volumes[mounts["/app/data"]]
    assert "persistentVolumeClaim" in volumes[mounts["/app/.devops_ai/incidents"]]
    assert "emptyDir" in volumes[mounts["/tmp"]]


def test_pvcs_configmap_rbac_and_clusterip_services():
    """Verify PVCs, ConfigMap multiprocess vars, least-privilege RBAC, and ClusterIP services."""
    pvcs = _load_yaml_docs(K8S_BASE / "pvc.yaml")
    pvc_names = {p["metadata"]["name"]: p for p in pvcs}
    assert pvc_names["devops-ai-data-pvc"]["spec"]["accessModes"] == ["ReadWriteOnce"]
    assert pvc_names["devops-ai-incidents-pvc"]["spec"]["accessModes"] == ["ReadWriteOnce"]

    cm = _load_yaml_docs(K8S_BASE / "configmap.yaml")[0]
    assert cm["data"]["PROMETHEUS_MULTIPROC_DIR"] == "/app/data/metrics_spool"
    assert cm["data"]["LOG_FORMAT"] == "json"
    assert cm["data"]["HOME"] == "/tmp"

    rbac_docs = _load_yaml_docs(K8S_BASE / "serviceaccount-rbac.yaml")
    sa = next(d for d in rbac_docs if d["kind"] == "ServiceAccount")
    assert sa["automountServiceAccountToken"] is False
    role = next(d for d in rbac_docs if d["kind"] == "Role")
    for rule in role["rules"]:
        assert set(rule["verbs"]).issubset({"get", "list"})

    # Confirm ClusterIP-only across base and optional monitoring Services, zero Ingress
    for path in K8S_ROOT.rglob("*.yaml"):
        for doc in _load_yaml_docs(path):
            assert doc.get("kind") != "Ingress", f"Unexpected Ingress found in {path}"
            if doc.get("kind") == "Service":
                assert doc["spec"]["type"] == "ClusterIP", f"Service must be ClusterIP in {path}"

    app_svc = _load_yaml_docs(K8S_BASE / "service.yaml")[0]
    assert app_svc["metadata"]["annotations"]["prometheus.io/scrape"] == "true"
    assert app_svc["metadata"]["annotations"]["prometheus.io/path"] == "/metrics"
    assert app_svc["metadata"]["annotations"]["prometheus.io/port"] == "9090"


def test_monitoring_manifests_and_no_embedded_secrets():
    """Verify optional Prometheus/Grafana manifests and absence of real secrets across k8s/."""
    prom_docs = _load_yaml_docs(K8S_BASE / "monitoring" / "prometheus.yaml")
    prom_cm = next(d for d in prom_docs if d["kind"] == "ConfigMap")
    scrape_cfg = yaml.safe_load(prom_cm["data"]["prometheus.yml"])
    jobs = {j["job_name"]: j for j in scrape_cfg["scrape_configs"]}
    assert "devops-ai" in jobs
    assert jobs["devops-ai"]["metrics_path"] == "/metrics"

    graf_docs = _load_yaml_docs(K8S_BASE / "monitoring" / "grafana.yaml")
    graf_dep = next(d for d in graf_docs if d["kind"] == "Deployment")
    graf_env = {e["name"]: e for e in graf_dep["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert "secretKeyRef" in graf_env["GF_SECURITY_ADMIN_PASSWORD"]["valueFrom"]

    secret_tmpl = _load_yaml_docs(K8S_BASE / "secret.example.yaml")[0]
    assert secret_tmpl["kind"] == "Secret"
    assert "YOUR_GEMINI_API_KEY_HERE" in secret_tmpl["stringData"]["GOOGLE_API_KEY"]

    for path in K8S_ROOT.rglob("*.yaml"):
        raw = path.read_text(encoding="utf-8")
        assert not re.search(r"AIza[0-9A-Za-z-_]{20,}", raw), f"Real Google key in {path}"


@pytest.mark.skipif(shutil.which("kubectl") is None, reason="kubectl CLI not installed on PATH")
def test_kubectl_kustomize_renders_base_and_local_overlay():
    """Verify kubectl kustomize builds base and local overlay without errors."""
    base_res = subprocess.run(
        ["kubectl", "kustomize", str(K8S_BASE)],
        capture_output=True,
        text=True,
        check=True,
    )
    base_docs = [d for d in yaml.safe_load_all(base_res.stdout) if d]
    assert any(d.get("kind") == "Deployment" for d in base_docs)

    local_res = subprocess.run(
        ["kubectl", "kustomize", str(K8S_LOCAL)],
        capture_output=True,
        text=True,
        check=True,
    )
    local_docs = [d for d in yaml.safe_load_all(local_res.stdout) if d]
    local_dep = next(d for d in local_docs if d.get("kind") == "Deployment")
    container = local_dep["spec"]["template"]["spec"]["containers"][0]
    assert container["image"] == "devops-ai:local"
    assert container["imagePullPolicy"] == "IfNotPresent"
    assert any(d.get("kind") == "NetworkPolicy" for d in base_docs)
    assert any(d.get("kind") == "NetworkPolicy" for d in local_docs)


def test_network_policy_and_mandatory_grafana_secret():
    """Verify scoped NetworkPolicy selectors/rules and mandatory Grafana Secret requirements."""
    np_doc = _load_yaml_docs(K8S_BASE / "networkpolicy.yaml")[0]
    assert np_doc["apiVersion"] == "networking.k8s.io/v1"
    assert np_doc["kind"] == "NetworkPolicy"
    assert np_doc["metadata"]["namespace"] == "devops-ai"

    spec = np_doc["spec"]
    assert spec["podSelector"]["matchLabels"] == {
        "app.kubernetes.io/name": "devops-ai",
        "app.kubernetes.io/component": "metrics-server",
    }
    assert set(spec["policyTypes"]) == {"Ingress", "Egress"}

    # Ingress allows TCP 9090 only from same-namespace prometheus and monitoring namespace
    assert len(spec["ingress"]) == 1
    ing = spec["ingress"][0]
    assert ing["ports"] == [{"protocol": "TCP", "port": 9090}]
    ing_from = ing["from"]
    assert {"podSelector": {"matchLabels": {"app.kubernetes.io/name": "prometheus"}}} in ing_from
    assert {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "monitoring"}}
    } in ing_from
    assert {} not in ing_from

    # Egress allows kube-system DNS (UDP/TCP 53), HTTPS 443, and Ollama 11434 excluding metadata IP
    egress_rules = spec["egress"]
    dns_rule = next(
        (
            r
            for r in egress_rules
            if any(
                t.get("namespaceSelector", {})
                .get("matchLabels", {})
                .get("kubernetes.io/metadata.name")
                == "kube-system"
                for t in r.get("to", [])
            )
        ),
        None,
    )
    assert dns_rule is not None
    assert {"protocol": "UDP", "port": 53} in dns_rule["ports"]
    assert {"protocol": "TCP", "port": 53} in dns_rule["ports"]

    for expected_port in (443, 11434):
        port_rule = next(
            (
                r
                for r in egress_rules
                if {"protocol": "TCP", "port": expected_port} in r.get("ports", [])
            ),
            None,
        )
        assert port_rule is not None, f"Missing egress rule for TCP {expected_port}"
        ip_blocks = [t["ipBlock"] for t in port_rule["to"] if "ipBlock" in t]
        assert ip_blocks, f"Expected ipBlock for TCP {expected_port}"
        assert "169.254.169.254/32" in ip_blocks[0].get("except", [])

    # Negative regression guards: zero portless egress and zero Kubernetes API-server ports
    allowed_egress_ports = {53, 443, 11434}
    for rule in egress_rules:
        ports = rule.get("ports", [])
        assert ports, "Every NetworkPolicy egress rule must specify explicit ports"
        for port_entry in ports:
            assert port_entry["port"] in allowed_egress_ports, (
                f"Unexpected egress port allowed: {port_entry}"
            )

    # Mandatory Grafana admin Secret must NOT set optional: true
    graf_docs = _load_yaml_docs(K8S_BASE / "monitoring" / "grafana.yaml")
    graf_dep = next(d for d in graf_docs if d["kind"] == "Deployment")
    graf_env = {e["name"]: e for e in graf_dep["spec"]["template"]["spec"]["containers"][0]["env"]}
    for var_name in ("GF_SECURITY_ADMIN_USER", "GF_SECURITY_ADMIN_PASSWORD"):
        ref = graf_env[var_name]["valueFrom"]["secretKeyRef"]
        assert ref["name"] == "devops-ai-grafana-secrets"
        assert ref.get("optional") is not True
