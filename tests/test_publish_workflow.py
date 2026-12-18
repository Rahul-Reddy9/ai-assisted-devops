# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Tests for GitHub Container Registry (GHCR) publishing workflow and release configuration."""

from pathlib import Path
import re
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
PUBLISH_WORKFLOW_FILE = REPO_ROOT / ".github" / "workflows" / "publish.yml"
COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"


@pytest.fixture(scope="module")
def publish_workflow() -> dict:
    """Parse and return .github/workflows/publish.yml data."""
    assert PUBLISH_WORKFLOW_FILE.is_file(), (
        f"Publish workflow file not found at {PUBLISH_WORKFLOW_FILE}"
    )
    raw = PUBLISH_WORKFLOW_FILE.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert isinstance(data, dict), "publish.yml must parse to a dictionary"
    return data


@pytest.fixture(scope="module")
def compose_data() -> dict:
    """Parse and return docker-compose.yml data."""
    assert COMPOSE_FILE.is_file(), f"docker-compose.yml not found at {COMPOSE_FILE}"
    raw = COMPOSE_FILE.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert isinstance(data, dict), "docker-compose.yml must parse to a dictionary"
    return data


def test_publish_workflow_triggers(publish_workflow: dict):
    """Verify publish workflow triggers on main, v* tags, dispatch, and NEVER on pull_request."""
    triggers = publish_workflow.get("on") or publish_workflow.get(True)
    assert triggers is not None, "Workflow must define 'on' triggers"

    if isinstance(triggers, dict):
        # Push triggers
        assert "push" in triggers, "Workflow must trigger on 'push'"
        push_cfg = triggers["push"]
        branches = push_cfg.get("branches", [])
        assert "main" in branches, "Push trigger must include 'main' branch"

        tags = push_cfg.get("tags", [])
        assert any("v*" in tag for tag in tags), "Push trigger must include 'v*' version tags"

        # Manual trigger
        assert "workflow_dispatch" in triggers, "Workflow must support manual 'workflow_dispatch'"

    # Verify workflow triggers and no pull_request_target
    assert "pull_request_target" not in triggers, (
        "Publish workflow must NEVER trigger on pull_request_target events"
    )


def test_publish_matrix_targets_and_backward_compatibility(publish_workflow: dict):
    """Verify 3-target matrix covers observability, api, and frontend with fail-fast: false."""
    publish_job = publish_workflow["jobs"]["publish"]
    strategy = publish_job.get("strategy", {})
    assert strategy.get("fail-fast") is False, "Matrix must set fail-fast: false"

    entries = strategy.get("matrix", {}).get("include", [])
    assert len(entries) == 3, f"Expected 3 matrix targets, got {len(entries)}"
    by_name = {entry["name"]: entry for entry in entries}
    assert set(by_name.keys()) == {"observability", "api", "frontend"}

    obs = by_name["observability"]
    assert obs["image_suffix"] == ""
    assert obs["context"] == "."
    assert obs["dockerfile"] == "./Dockerfile"
    assert obs["target"] == "runtime"
    assert obs["trivy_ignore_chromadb"] is True

    api = by_name["api"]
    assert api["image_suffix"] == "-api"
    assert api["context"] == "."
    assert api["dockerfile"] == "./Dockerfile"
    assert api["target"] == "api-runtime"
    assert api["trivy_ignore_chromadb"] is True

    fe = by_name["frontend"]
    assert fe["image_suffix"] == "-frontend"
    assert fe["context"] == "./frontend"
    assert fe["dockerfile"] == "./frontend/Dockerfile"
    assert fe["target"] == "runtime"
    assert fe["trivy_ignore_chromadb"] is False

    # Distinct GHA cache scopes prevent cross-target cache collisions
    scopes = [entry["cache_scope"] for entry in entries]
    assert len(set(scopes)) == 3


def test_publish_workflow_permissions_and_concurrency(publish_workflow: dict):
    """Verify minimal permissions (including attestation) and non-canceling concurrency."""
    perms = publish_workflow.get("permissions", {})
    assert perms.get("contents") == "read", "Workflow must restrict contents permission to 'read'"
    assert perms.get("packages") == "write", (
        "Workflow requires 'packages: write' to publish to GHCR"
    )
    assert perms.get("id-token") == "write", (
        "Workflow requires 'id-token: write' for Sigstore OIDC build provenance attestation"
    )
    assert perms.get("attestations") == "write", (
        "Workflow requires 'attestations: write' to publish provenance attestations"
    )

    # Ensure no overly broad permissions beyond the four justified keys
    expected_perm_keys = {"contents", "packages", "id-token", "attestations"}
    assert set(perms.keys()) == expected_perm_keys, (
        f"Workflow permissions must be strictly {expected_perm_keys}, got: {perms}"
    )

    assert "concurrency" in publish_workflow, "Workflow must define concurrency management"
    assert publish_workflow["concurrency"].get("cancel-in-progress") is False, (
        "Publish workflow concurrency must set cancel-in-progress: false to avoid aborting releases"
    )


def test_publish_job_steps_and_actions(publish_workflow: dict):
    """Verify publish job configures Buildx, GHCR login, metadata extraction, and build-push."""
    assert "jobs" in publish_workflow, "Workflow must define 'jobs'"
    jobs = publish_workflow["jobs"]
    assert "publish" in jobs, "Workflow must define 'publish' job"

    publish_job = jobs["publish"]
    steps = publish_job.get("steps", [])
    step_uses = [s.get("uses", "") for s in steps if "uses" in s]

    # Checkout
    assert any("actions/checkout" in use for use in step_uses), "Must use actions/checkout"

    # Buildx
    assert any("docker/setup-buildx-action" in use for use in step_uses), (
        "Must configure docker/setup-buildx-action"
    )

    # Login to GHCR
    login_step = next((s for s in steps if "docker/login-action" in s.get("uses", "")), None)
    assert login_step is not None, "Must include docker/login-action step"
    login_with = login_step.get("with", {})
    assert login_with.get("registry") == "ghcr.io", "Registry must be 'ghcr.io'"
    assert "${{ secrets.GITHUB_TOKEN }}" in str(login_with.get("password")), (
        "Must authenticate using GITHUB_TOKEN secret"
    )

    # Metadata extraction
    meta_step = next((s for s in steps if "docker/metadata-action" in s.get("uses", "")), None)
    assert meta_step is not None, "Must include docker/metadata-action step"
    meta_with = meta_step.get("with", {})
    images = str(meta_with.get("images", ""))
    assert "steps.image.outputs.name" in images, (
        f"Metadata images must use steps.image.outputs.name, got: {images}"
    )

    # Local Scan Build and Publish Build
    build_steps = [s for s in steps if "docker/build-push-action" in s.get("uses", "")]
    assert len(build_steps) == 2, "Expected local scan build and push build steps"
    scan_with = build_steps[0].get("with", {})
    push_with = build_steps[1].get("with", {})
    assert scan_with.get("push") is False
    assert scan_with.get("load") is True
    assert push_with.get("push") is True, "Publish build-push action must set push: true"
    for cfg in (scan_with, push_with):
        assert "${{ matrix.context }}" in str(cfg.get("context", ""))
        assert "${{ matrix.dockerfile }}" in str(cfg.get("file", ""))
        assert "${{ matrix.target }}" in str(cfg.get("target", ""))
        assert "${{ matrix.cache_scope }}" in str(cfg.get("cache-from", ""))
        assert "${{ matrix.cache_scope }}" in str(cfg.get("cache-to", ""))


def test_docker_build_context_and_files():
    """Verify Dockerfile is at repository root and required packaging assets exist in build context."""
    dockerfile = REPO_ROOT / "Dockerfile"
    assert dockerfile.is_file(), "Dockerfile must exist at repository root"

    # Verify root packaging assets required by the Dockerfile builder stage
    required_assets = ["pyproject.toml", "README.md", "LICENSE", "NOTICE"]
    for asset_name in required_assets:
        asset_path = REPO_ROOT / asset_name
        assert asset_path.is_file(), f"Required build context file '{asset_name}' must exist"

    # Verify source directory
    src_dir = REPO_ROOT / "src" / "devops_ai"
    assert src_dir.is_dir(), "Required build context directory 'src/devops_ai' must exist"

    # Verify .dockerignore does not exclude required packaging assets
    dockerignore_file = REPO_ROOT / ".dockerignore"
    assert dockerignore_file.is_file(), ".dockerignore must exist at repository root"
    dockerignore_content = dockerignore_file.read_text(encoding="utf-8")
    for asset_name in required_assets:
        assert (
            f"\n{asset_name}\n" not in dockerignore_content
            and f"\n{asset_name}/" not in dockerignore_content
        ), f".dockerignore must not exclude '{asset_name}'"


def test_publish_metadata_tagging_strategy(publish_workflow: dict):
    """Verify Docker metadata tags include branch, semver, sha, and latest restricted to default branch.

    Policy:
    - Default-branch (main) builds publish latest (enable={{is_default_branch}}).
    - Version-tag (v*) builds publish semantic version tags and SHA tags.
    - Version-tag builds do NOT publish latest unless explicitly configured.
    """
    publish_job = publish_workflow["jobs"]["publish"]
    steps = publish_job.get("steps", [])
    meta_step = next((s for s in steps if "docker/metadata-action" in s.get("uses", "")), None)
    assert meta_step is not None

    tags_raw = meta_step.get("with", {}).get("tags", "")
    assert "type=ref,event=branch" in tags_raw, "Must generate branch ref tag"
    assert "type=semver,pattern={{version}}" in tags_raw, "Must generate full semantic version tag"
    assert "type=semver,pattern={{major}}.{{minor}}" in tags_raw, (
        "Must generate major.minor semantic version tag"
    )
    assert "type=semver,pattern={{major}}" in tags_raw, "Must generate major semantic version tag"
    assert "type=sha,prefix=sha-,format=short" in tags_raw, "Must generate short git SHA tag"
    assert "type=raw,value=latest,enable={{is_default_branch}}" in tags_raw, (
        "Must configure latest tag strictly with 'enable={{is_default_branch}}' so version-tag builds do not publish latest"
    )


def test_no_hardcoded_secrets_in_publish_workflow():
    """Verify publish workflow does not contain hardcoded credentials or personal tokens."""
    raw = PUBLISH_WORKFLOW_FILE.read_text(encoding="utf-8")
    assert "ghp_" not in raw, "Personal access token detected in publish workflow"
    assert "github_pat_" not in raw, "Fine-grained personal access token detected"
    assert "password:" in raw
    assert "${{ secrets.GITHUB_TOKEN }}" in raw, "Must use standard GITHUB_TOKEN"


def test_compose_published_image_compatibility(compose_data: dict):
    """Verify docker-compose.yml supports DEVOPS_AI_IMAGE override while defaulting to local build."""
    svc = compose_data["services"]["devops-ai"]
    raw_compose = COMPOSE_FILE.read_text(encoding="utf-8")

    # Assert environment variable override pattern in raw YAML
    assert "DEVOPS_AI_IMAGE" in raw_compose, (
        "docker-compose.yml must support DEVOPS_AI_IMAGE environment variable"
    )
    assert "${DEVOPS_AI_IMAGE:-devops-ai:local}" in raw_compose, (
        "docker-compose.yml must default to 'devops-ai:local'"
    )

    # Verify build configuration is preserved
    assert "build" in svc, "Build configuration must remain in docker-compose.yml"
    assert svc["build"]["context"] == ".", "Build context must remain '.'"


def test_publish_actions_pinned_to_commit_sha(publish_workflow: dict):
    """Verify every third-party GitHub Action in publish.yml is pinned to a 40-char commit SHA."""
    sha_pattern = re.compile(r"^[^/@]+/[^/@]+@[0-9a-f]{40}$")
    steps = publish_workflow["jobs"]["publish"].get("steps", [])
    for step in steps:
        uses = step.get("uses")
        if uses:
            assert sha_pattern.match(uses), (
                f"Action '{uses}' in publish workflow must be pinned to a 40-char commit SHA"
            )


def test_publish_sbom_provenance_and_trivy_gate(publish_workflow: dict):
    """Verify SBOM, provenance attestation, and pre-push Trivy CRITICAL vulnerability gating."""
    steps = publish_workflow["jobs"]["publish"].get("steps", [])

    # Build and push (second build-push-action) must enable SBOM and max-mode provenance
    build_steps = [s for s in steps if "docker/build-push-action" in s.get("uses", "")]
    assert len(build_steps) == 2
    build_with = build_steps[1].get("with", {})
    assert build_with.get("sbom") is True, "Buildx must generate SBOM (sbom: true)"
    assert build_with.get("provenance") == "mode=max", (
        "Buildx must emit SLSA provenance in mode=max"
    )

    # Signed provenance attestation via actions/attest-build-provenance
    attest_step = next(
        (s for s in steps if "actions/attest-build-provenance" in s.get("uses", "")), None
    )
    assert attest_step is not None, "Publish workflow must attest build provenance"
    attest_with = attest_step.get("with", {})
    assert attest_with.get("push-to-registry") is True
    assert "steps.image.outputs.name" in str(attest_with.get("subject-name", ""))
    assert "steps.push.outputs.digest" in str(attest_with.get("subject-digest", ""))

    # Trivy reporting (HIGH,CRITICAL) and CRITICAL gates (scoped + no-exclusion) must run BEFORE push
    trivy_indices = [
        idx for idx, s in enumerate(steps) if "aquasecurity/trivy-action" in s.get("uses", "")
    ]
    push_idx = [
        idx for idx, s in enumerate(steps) if "docker/build-push-action" in s.get("uses", "")
    ][1]
    assert len(trivy_indices) == 3, (
        "Expected Trivy reporting step, ChromaDB-scoped CRITICAL gate, and no-exclusion CRITICAL gate"
    )
    assert all(idx < push_idx for idx in trivy_indices), (
        "Trivy container vulnerability scans must run before pushing to GHCR"
    )

    report_with = steps[trivy_indices[0]].get("with", {})
    scoped_gate_with = steps[trivy_indices[1]].get("with", {})
    strict_gate_with = steps[trivy_indices[2]].get("with", {})
    assert str(report_with.get("exit-code")) == "0"
    assert "HIGH" in str(report_with.get("severity", ""))
    assert str(scoped_gate_with.get("exit-code")) == "1"
    assert scoped_gate_with.get("severity") == "CRITICAL"
    assert scoped_gate_with.get("ignore-unfixed") is False
    assert scoped_gate_with.get("trivyignores") == ".trivyignore.chromadb"
    assert "matrix.trivy_ignore_chromadb" in str(steps[trivy_indices[1]].get("if", ""))
    assert str(strict_gate_with.get("exit-code")) == "1"
    assert strict_gate_with.get("severity") == "CRITICAL"
    assert strict_gate_with.get("ignore-unfixed") is False
    assert "trivyignores" not in strict_gate_with
    assert "!matrix.trivy_ignore_chromadb" in str(steps[trivy_indices[2]].get("if", ""))


def test_publish_trivy_exclusions_cleanup_and_scan_parity(publish_workflow: dict):
    """Verify narrow ChromaDB Trivy exclusions, always() cleanup, and scan/publish parity."""
    steps = publish_workflow["jobs"]["publish"].get("steps", [])

    meta_idx = next(
        idx for idx, s in enumerate(steps) if "docker/metadata-action" in s.get("uses", "")
    )
    scan_build_idx = next(
        idx
        for idx, s in enumerate(steps)
        if "Build Local Image for Vulnerability Scan" in s.get("name", "")
    )
    login_idx = next(
        idx for idx, s in enumerate(steps) if "docker/login-action" in s.get("uses", "")
    )
    gate_idx = next(
        idx
        for idx, s in enumerate(steps)
        if "Fail on Confirmed CRITICAL Vulnerabilities" in s.get("name", "")
    )
    prep_step = next(
        (s for s in steps if "Prepare Scoped ChromaDB Advisory Exclusions" in s.get("name", "")),
        None,
    )
    cleanup_idx = next(
        idx
        for idx, s in enumerate(steps)
        if "Clean Up Temporary Trivy Ignore File" in s.get("name", "")
    )

    assert meta_idx < scan_build_idx, "Metadata labels must be extracted before local scan build"
    assert gate_idx < cleanup_idx < login_idx, (
        "Trivy CRITICAL gate and cleanup must execute before GHCR registry login"
    )

    scan_step = steps[scan_build_idx]
    scan_with = scan_step.get("with", {})
    assert scan_with.get("tags") == "devops-ai-${{ matrix.name }}:trivy-scan"
    assert "${{ matrix.dockerfile }}" in str(scan_with.get("file", ""))
    assert "steps.meta.outputs.labels" in str(scan_with.get("labels", ""))

    cleanup_step = steps[cleanup_idx]
    assert "always()" in str(cleanup_step.get("if", "")), (
        "Temporary Trivy ignore file cleanup must run with if: always()"
    )
    assert "rm -f .trivyignore.chromadb" in cleanup_step.get("run", "")

    assert prep_step is not None
    expected_ids = {
        "PYSEC-2026-311",
        "CVE-2026-45829",
        "GHSA-f4j7-r4q5-qw2c",
        "PYSEC-2026-3813",
        "CVE-2026-45830",
        "GHSA-2wm9-hf6c-p5cr",
        "PYSEC-2026-3814",
        "CVE-2026-45833",
        "GHSA-36p7-vc44-83pf",
        "PYSEC-2026-3815",
        "CVE-2026-45831",
        "GHSA-xph7-9rjv-w5fr",
    }
    prep_lines = [
        line.strip()
        for line in prep_step.get("run", "").splitlines()
        if line.strip() and not line.strip().startswith(("cat ", "EOF", "#"))
    ]
    assert set(prep_lines) == expected_ids, (
        f"Unexpected Trivy exclusion entries: {set(prep_lines) ^ expected_ids}"
    )
