# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Tests for GitHub Actions CI pipeline configuration and quality gates."""

from pathlib import Path
import re
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
CI_WORKFLOW_FILE = REPO_ROOT / ".github" / "workflows" / "ci.yml"


@pytest.fixture(scope="module")
def ci_workflow() -> dict:
    """Parse and return .github/workflows/ci.yml data."""
    assert CI_WORKFLOW_FILE.is_file(), f"CI workflow file not found at {CI_WORKFLOW_FILE}"
    raw = CI_WORKFLOW_FILE.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert isinstance(data, dict), "ci.yml must parse to a dictionary"
    return data


def test_ci_workflow_triggers_and_permissions(ci_workflow: dict):
    """Verify CI workflow triggers on push/PR to main, dispatch, and sets read permissions."""
    # Verify triggers - PyYAML parses 'on' as boolean True unless quoted or keyed as True
    triggers = ci_workflow.get("on") or ci_workflow.get(True)
    assert triggers is not None, "Workflow must define 'on' triggers"

    if isinstance(triggers, dict):
        assert "push" in triggers, "Workflow must trigger on 'push'"
        assert "main" in triggers["push"].get("branches", []), "Push must target 'main'"
        assert "pull_request" in triggers, "Workflow must trigger on 'pull_request'"
        assert "main" in triggers["pull_request"].get("branches", []), "PR must target 'main'"
        assert "workflow_dispatch" in triggers, "Workflow must allow manual 'workflow_dispatch'"

    # Verify least privilege permissions
    perms = ci_workflow.get("permissions", {})
    assert perms.get("contents") == "read", "Workflow must restrict permissions to 'contents: read'"

    # Verify concurrency control
    assert "concurrency" in ci_workflow, "Workflow must define concurrency controls"


def test_ci_jobs_declared(ci_workflow: dict):
    """Verify all four required CI jobs are declared."""
    assert "jobs" in ci_workflow, "Workflow must define 'jobs'"
    jobs = ci_workflow["jobs"]
    expected_jobs = {"quality", "test", "build", "security"}
    assert expected_jobs.issubset(set(jobs.keys())), (
        f"CI workflow missing expected jobs. Defined: {set(jobs.keys())}, expected: {expected_jobs}"
    )


def test_test_job_matrix_coverage(ci_workflow: dict):
    """Verify test job covers all supported Python versions: 3.10, 3.11, 3.12, 3.13."""
    test_job = ci_workflow["jobs"]["test"]
    strategy = test_job.get("strategy", {})
    matrix = strategy.get("matrix", {})
    versions = [str(v) for v in matrix.get("python-version", [])]

    assert "3.10" in versions, "Python 3.10 must be in test matrix"
    assert "3.11" in versions, "Python 3.11 must be in test matrix"
    assert "3.12" in versions, "Python 3.12 must be in test matrix"
    assert "3.13" in versions, "Python 3.13 must be in test matrix"

    # Verify pytest execution step and dependencies
    steps = test_job.get("steps", [])
    step_commands = [s.get("run", "") for s in steps if "run" in s]
    assert any("pytest" in cmd for cmd in step_commands), "Test job must execute pytest"
    installed_extras: set[str] = set()
    for cmd in step_commands:
        for match in re.finditer(r"pip\s+install\s+-e\s+[\"']?\.\[([^\]]+)\][\"']?", cmd):
            installed_extras.update(
                extra.strip() for extra in match.group(1).split(",") if extra.strip()
            )
    required_extras = {"dev", "full", "api", "sqlite-vec"}
    assert required_extras.issubset(installed_extras), (
        f"Test job must install extras {sorted(required_extras)}, found {sorted(installed_extras)}"
    )

    # Verify NO_COLOR terminal environment for ANSI-resilient testing
    pytest_step = next((s for s in steps if "pytest" in s.get("run", "")), None)
    assert pytest_step is not None, "Test job must contain a pytest step"
    step_env = pytest_step.get("env", {})
    assert step_env.get("NO_COLOR") == "1", "Test job must configure NO_COLOR=1"


def test_quality_job_configuration(ci_workflow: dict):
    """Verify quality job pins stable Ruff and executes check and format checks."""
    quality_job = ci_workflow["jobs"]["quality"]
    steps = quality_job.get("steps", [])
    step_commands = [s.get("run", "") for s in steps if "run" in s]

    assert any("ruff==0.14.10" in cmd for cmd in step_commands), (
        "Quality job must pin ruff version to 0.14.10"
    )
    assert any("ruff check" in cmd for cmd in step_commands), "Quality job must run 'ruff check'"
    assert any("ruff format --check" in cmd for cmd in step_commands), (
        "Quality job must run 'ruff format --check'"
    )


def test_ruff_pyproject_lint_configuration():
    """Verify pyproject.toml defines explicit lint rule selection."""
    try:
        import tomllib
    except ModuleNotFoundError:
        import tomli as tomllib  # type: ignore[no-redef]

    pyproject_file = REPO_ROOT / "pyproject.toml"
    assert pyproject_file.is_file(), "pyproject.toml must exist"
    data = tomllib.loads(pyproject_file.read_text(encoding="utf-8"))

    tool_ruff = data.get("tool", {}).get("ruff", {})
    assert tool_ruff.get("line-length") == 100, "Ruff line-length must be 100"
    assert tool_ruff.get("target-version") == "py310", "Ruff target-version must be py310"

    lint_cfg = tool_ruff.get("lint", {})
    assert lint_cfg.get("select") == ["E", "F"], "Ruff lint select must be ['E', 'F']"
    assert "E501" in lint_cfg.get("ignore", []), "E501 must be ignored in favor of formatter"


def test_build_job_configuration(ci_workflow: dict):
    """Verify build job compiles wheel and uploads artifact."""
    build_job = ci_workflow["jobs"]["build"]
    steps = build_job.get("steps", [])
    step_commands = [s.get("run", "") for s in steps if "run" in s]

    assert any("build --wheel" in cmd for cmd in step_commands), (
        "Build job must execute 'python -m build --wheel'"
    )

    # Verify upload-artifact action
    action_uses = [s.get("uses", "") for s in steps if "uses" in s]
    assert any("actions/upload-artifact" in use for use in action_uses), (
        "Build job must use actions/upload-artifact to preserve wheels"
    )


def test_security_job_configuration(ci_workflow: dict):
    """Verify security job upgrades setuptools, executes pip-audit, and strictly restricts exemptions."""
    sec_job = ci_workflow["jobs"]["security"]
    steps = sec_job.get("steps", [])
    step_commands = [s.get("run", "") for s in steps if "run" in s]

    assert any("pip-audit" in cmd for cmd in step_commands), "Security job must execute pip-audit"
    assert any("setuptools>=84.1.0" in cmd for cmd in step_commands), (
        "Security job must upgrade setuptools to >=84.1.0 to address runner CVEs"
    )

    # Ensure no suppression bypasses (|| true) and verify only approved unpatched ChromaDB CVEs are listed
    audit_step = next(
        (s for s in steps if "Run Dependency Security Audit" in s.get("name", "")), None
    )
    assert audit_step is not None, "Security job must have a 'Run Dependency Security Audit' step"
    audit_cmd = audit_step.get("run", "")
    assert "|| true" not in audit_cmd, "Security audit must not bypass non-zero exit codes"
    assert "--ignore-vuln" in audit_cmd, (
        "Security audit must document narrow upstream ChromaDB exemptions"
    )
    # Verify exemptions are strictly restricted to the verified unpatched upstream ChromaDB IDs
    expected_ignored = {
        "PYSEC-2026-311",
        "PYSEC-2026-3813",
        "PYSEC-2026-3814",
        "PYSEC-2026-3815",
        "PYSEC-2026-4403",
        "PYSEC-2026-4404",
        "PYSEC-2026-4405",
        "PYSEC-2026-4406",
    }
    found_ignored = set(re.findall(r"--ignore-vuln\s+([A-Z0-9-]+)", audit_cmd))
    assert found_ignored == expected_ignored, (
        f"Unexpected pip-audit exemptions: {found_ignored - expected_ignored}"
    )

    # Security install step must include production [observability] extras matching Dockerfile
    assert any(".[observability]" in cmd for cmd in step_commands), (
        "Security job must install '.[observability]' to audit production container dependencies"
    )


def test_ci_actions_pinned_to_commit_sha(ci_workflow: dict):
    """Verify every third-party GitHub Action in CI is pinned to a full 40-char commit SHA."""
    sha_pattern = re.compile(r"^[^/@]+/[^/@]+@[0-9a-f]{40}$")
    for job_name, job_cfg in ci_workflow.get("jobs", {}).items():
        for step in job_cfg.get("steps", []):
            uses = step.get("uses")
            if uses:
                assert sha_pattern.match(uses), (
                    f"Action '{uses}' in CI job '{job_name}' must be pinned to a 40-char commit SHA"
                )


def test_frontend_job_configuration(ci_workflow: dict):
    """Verify frontend job runs npm ci, typecheck, lint, and Vitest with Node 22 cache."""
    jobs = ci_workflow.get("jobs", {})
    assert "frontend" in jobs, "CI workflow must declare 'frontend' job"
    frontend_job = jobs["frontend"]
    steps = frontend_job.get("steps", [])
    step_commands = [s.get("run", "") for s in steps if "run" in s]

    assert any("npm ci" in cmd for cmd in step_commands), "Frontend job must use 'npm ci'"
    assert any("npm run typecheck" in cmd for cmd in step_commands), (
        "Frontend job must run 'npm run typecheck'"
    )
    assert any("npm run lint" in cmd for cmd in step_commands), (
        "Frontend job must run 'npm run lint'"
    )
    assert any("npm test" in cmd for cmd in step_commands), "Frontend job must run 'npm test'"

    setup_node = next((s for s in steps if "actions/setup-node" in s.get("uses", "")), None)
    assert setup_node is not None, "Frontend job must use actions/setup-node"
    node_with = setup_node.get("with", {})
    assert str(node_with.get("node-version")) == "22"
    assert node_with.get("cache") == "npm"
    assert node_with.get("cache-dependency-path") == "frontend/package-lock.json"


def test_docker_validation_job_configuration(ci_workflow: dict):
    """Verify docker-validation runs Compose, smoke, Playwright E2E, and safe cleanup."""
    jobs = ci_workflow.get("jobs", {})
    assert "docker-validation" in jobs, "CI workflow must declare 'docker-validation' job"
    docker_job = jobs["docker-validation"]
    assert docker_job.get("timeout-minutes") == 20
    job_env = docker_job.get("env", {})
    assert "COMPOSE_PROJECT_NAME" in job_env
    assert job_env.get("E2E_BASE_URL") == "http://127.0.0.1:3001"

    steps = docker_job.get("steps", [])
    step_commands = "\n".join(s.get("run", "") for s in steps if "run" in s)

    assert "docker compose -f docker-compose.yml config --quiet" in step_commands
    assert "docker compose -f docker-compose.fullstack.yml config --quiet" in step_commands
    assert "--wait" in step_commands
    assert "exit 1" in step_commands
    assert "scripts/smoke_fullstack.py" in step_commands
    assert "playwright install --with-deps chromium" in step_commands
    assert "playwright test" in step_commands
    assert "down --remove-orphans" in step_commands
    assert "down -v" not in step_commands

    build_steps = [s for s in steps if "docker/build-push-action" in s.get("uses", "")]
    assert len(build_steps) == 2
    for step in build_steps:
        assert step.get("with", {}).get("push") is False
        assert step.get("with", {}).get("load") is True

    upload_step = next((s for s in steps if "actions/upload-artifact" in s.get("uses", "")), None)
    assert upload_step is not None
    assert upload_step.get("if") == "failure()"

    cleanup_step = next((s for s in steps if "down --remove-orphans" in s.get("run", "")), None)
    assert cleanup_step is not None
    assert cleanup_step.get("if") == "always()"


def test_frontend_nginx_security_and_cache_configuration():
    """Verify frontend/nginx.conf configures security headers, cache policy, proxy, and SPA fallback."""
    nginx_conf = REPO_ROOT / "frontend" / "nginx.conf"
    assert nginx_conf.is_file(), "frontend/nginx.conf must exist"
    content = nginx_conf.read_text(encoding="utf-8")

    assert 'X-Content-Type-Options "nosniff"' in content
    assert 'X-Frame-Options "DENY"' in content
    assert 'Referrer-Policy "strict-origin-when-cross-origin"' in content
    assert "Content-Security-Policy" in content
    assert "location = /index.html" in content
    assert "no-cache, no-store, must-revalidate" in content
    assert "location /assets/" in content
    assert "immutable" in content
    assert "location /api/" in content
    assert "proxy_pass http://api:8000/api/;" in content
    assert "location = /healthz" in content
    assert "try_files $uri $uri/ /index.html;" in content
