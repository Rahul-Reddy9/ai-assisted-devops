# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Validation tests for Phase 8.4 operational runbooks and internal documentation links."""

from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parent.parent
RUNBOOKS_DIR = REPO_ROOT / "docs" / "runbooks"
README_PATH = REPO_ROOT / "README.md"

LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")


def _extract_non_code_links(markdown_text: str) -> list[str]:
    links: list[str] = []
    in_fence = False
    for line in markdown_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for match in LINK_RE.finditer(line):
            links.append(match.group(1))
    return links


def test_required_runbook_files_exist_and_linked_from_readme():
    """Verify all required Phase 8.4 runbook files exist and README links to them."""
    expected = [
        "README.md",
        "deployment-docker-compose.md",
        "deployment-kubernetes.md",
        "operations-backup-recovery.md",
        "troubleshooting-and-security.md",
    ]
    for filename in expected:
        path = RUNBOOKS_DIR / filename
        assert path.is_file(), f"Missing required runbook: {path}"
        assert path.read_text(encoding="utf-8").strip(), f"Runbook is empty: {path}"

    readme_text = README_PATH.read_text(encoding="utf-8")
    assert "docs/runbooks/README.md" in readme_text
    assert "docs/runbooks/deployment-docker-compose.md" in readme_text
    assert "docs/runbooks/deployment-kubernetes.md" in readme_text
    assert "docs/runbooks/operations-backup-recovery.md" in readme_text
    assert "docs/runbooks/troubleshooting-and-security.md" in readme_text


def test_runbook_internal_relative_links_resolve():
    """Ensure every internal relative link in docs/runbooks/ targets an existing file or directory."""
    for md_file in sorted(RUNBOOKS_DIR.glob("*.md")):
        content = md_file.read_text(encoding="utf-8")
        for target in _extract_non_code_links(content):
            if target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            rel_path = target.split("#", 1)[0]
            if not rel_path:
                continue
            resolved = (md_file.parent / rel_path).resolve()
            assert resolved.exists(), (
                f"Broken relative link '{target}' in {md_file} (resolved: {resolved})"
            )


def test_runbooks_cover_critical_operational_constraints_and_no_secrets():
    """Verify runbooks accurately document offline compaction, single-replica limits, and no secrets."""
    ops = (RUNBOOKS_DIR / "operations-backup-recovery.md").read_text(encoding="utf-8")
    assert "compact_multiprocess_files" in ops
    assert "offline-only" in ops.lower()
    assert "docker compose restart devops-ai" in ops

    k8s_rb = (RUNBOOKS_DIR / "deployment-kubernetes.md").read_text(encoding="utf-8")
    assert "replicas: 1" in k8s_rb
    assert "Recreate" in k8s_rb
    assert "port-forward" in k8s_rb
    assert "kubectl" in k8s_rb
    assert "rollout undo" in k8s_rb
    assert "devops-ai-grafana-secrets" in k8s_rb
    assert "GRAFANA_ADMIN_USER" in k8s_rb
    assert "GRAFANA_ADMIN_PASSWORD" in k8s_rb
    assert "CreateContainerConfigError" in k8s_rb
    assert "@sha256:" in k8s_rb
    assert "docker buildx imagetools inspect" in k8s_rb
    assert "host.docker.internal" in k8s_rb
    assert "11434" in k8s_rb
    assert "169.254.169.254/32" in k8s_rb
    assert "networkpolicy.yaml" in k8s_rb

    compose_rb = (RUNBOOKS_DIR / "deployment-docker-compose.md").read_text(encoding="utf-8")
    assert ".env.production.example" in compose_rb
    assert "/readyz" in compose_rb
    assert "PROMETHEUS_MULTIPROC_DIR" in compose_rb

    sec_rb = (RUNBOOKS_DIR / "troubleshooting-and-security.md").read_text(encoding="utf-8")
    assert "10001" in sec_rb
    assert "readOnlyRootFilesystem" in sec_rb
    assert "ChromaDB" in sec_rb
    assert "psutil" in sec_rb

    for md_file in RUNBOOKS_DIR.glob("*.md"):
        text = md_file.read_text(encoding="utf-8")
        assert not re.search(r"AIza[0-9A-Za-z-_]{20,}", text), f"Real Google key in {md_file}"
