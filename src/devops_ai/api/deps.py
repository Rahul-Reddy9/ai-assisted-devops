# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Dependency container holding shared thread-safe API services."""

from dataclasses import dataclass

from devops_ai.api.db import (
    AuditLogRepository,
    DashboardDB,
    IncidentIndexRepository,
    JobRepository,
    KnowledgeDocumentRepository,
    SessionRepository,
    UserRepository,
)
from devops_ai.api.deployments_service import DeploymentsService
from devops_ai.api.finops_service import FinOpsService
from devops_ai.api.incident_service import IncidentService
from devops_ai.api.jobs import JobManager
from devops_ai.api.knowledge_service import KnowledgeService
from devops_ai.api.observability_service import (
    ComponentHealthService,
    LocalMetricsFallbackService,
    PrometheusQueryService,
)
from devops_ai.api.security import LoginRateLimiter, resolve_signing_key
from devops_ai.core.config import Settings
from devops_ai.observability.docker_monitor import DockerMonitor
from devops_ai.observability.k8s_monitor import K8sMonitor
from devops_ai.observability.provider_monitor import ProviderMonitor


@dataclass
class APIContainer:
    """Single-process API runtime state bound into FastAPI app.state."""

    settings: Settings
    signing_key: bytes
    db: DashboardDB
    users: UserRepository
    sessions: SessionRepository
    audit_logs: AuditLogRepository
    jobs_repo: JobRepository
    job_manager: JobManager
    rate_limiter: LoginRateLimiter
    docker_monitor: DockerMonitor
    k8s_monitor: K8sMonitor
    provider_monitor: ProviderMonitor
    prometheus_service: PrometheusQueryService
    component_health: ComponentHealthService
    metrics_reader: LocalMetricsFallbackService
    incident_index: IncidentIndexRepository
    incident_service: IncidentService
    knowledge_docs: KnowledgeDocumentRepository
    knowledge_service: KnowledgeService
    finops_service: FinOpsService
    deployments_service: DeploymentsService

    @classmethod
    def build(cls, settings: Settings) -> "APIContainer":
        signing_key = resolve_signing_key(settings)
        db = DashboardDB(settings.dashboard_db_path)
        db.initialize()

        users = UserRepository(db)
        sessions = SessionRepository(db)
        audit_logs = AuditLogRepository(db)
        jobs_repo = JobRepository(db)

        users.bootstrap_initial_admin(
            username=settings.devops_ai_admin_username,
            password=(
                settings.devops_ai_admin_password.get_secret_value()
                if settings.devops_ai_admin_password is not None
                else None
            ),
        )

        job_manager = JobManager(
            db=db,
            max_workers=settings.dashboard_max_concurrent_jobs,
            max_queued=settings.dashboard_max_queued_jobs,
            default_execution_timeout_seconds=settings.dashboard_job_execution_timeout_seconds,
            default_queue_timeout_seconds=settings.dashboard_job_queue_timeout_seconds,
        )
        job_manager.recover_stale_on_startup()

        rate_limiter = LoginRateLimiter(
            max_attempts=settings.dashboard_login_rate_limit_attempts,
            window_seconds=settings.dashboard_login_rate_limit_window_seconds,
        )
        provider_monitor = ProviderMonitor()
        prometheus_service = PrometheusQueryService(settings)
        component_health = ComponentHealthService(
            settings=settings,
            db=db,
            provider_monitor=provider_monitor,
            prometheus_service=prometheus_service,
        )
        metrics_reader = LocalMetricsFallbackService(
            settings=settings,
            prometheus_service=prometheus_service,
        )
        incident_index = IncidentIndexRepository(db)
        incident_service = IncidentService(
            settings=settings,
            incident_repo=None,
            index_repo=incident_index,
            audit_logs=audit_logs,
        )
        knowledge_docs = KnowledgeDocumentRepository(db)
        knowledge_service = KnowledgeService(
            settings=settings,
            doc_repo=knowledge_docs,
            audit_logs=audit_logs,
            job_manager=job_manager,
        )
        if (
            knowledge_docs.list_documents(status="PENDING", limit=1)[1]
            + knowledge_docs.list_documents(status="PROCESSING", limit=1)[1]
            > 0
        ):
            knowledge_service.recover_interrupted_ingestions()

        finops_service = FinOpsService(
            settings=settings,
            audit_logs=audit_logs,
        )
        deployments_service = DeploymentsService(
            settings=settings,
            component_health=component_health,
        )

        return cls(
            settings=settings,
            signing_key=signing_key,
            db=db,
            users=users,
            sessions=sessions,
            audit_logs=audit_logs,
            jobs_repo=jobs_repo,
            job_manager=job_manager,
            rate_limiter=rate_limiter,
            docker_monitor=DockerMonitor(),
            k8s_monitor=K8sMonitor(),
            provider_monitor=provider_monitor,
            prometheus_service=prometheus_service,
            component_health=component_health,
            metrics_reader=metrics_reader,
            incident_index=incident_index,
            incident_service=incident_service,
            knowledge_docs=knowledge_docs,
            knowledge_service=knowledge_service,
            finops_service=finops_service,
            deployments_service=deployments_service,
        )

    def close(self) -> None:
        # Preserve shared PROMETHEUS_MULTIPROC_DIR shards across API restarts;
        # process exit cleanup is handled cleanly via atexit in observability/metrics.py.
        self.job_manager.shutdown(wait=True)
        self.k8s_monitor.close()
        self.provider_monitor.close()
