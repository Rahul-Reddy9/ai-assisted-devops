# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""Versioned /api/v1 FastAPI router registry."""

from fastapi import APIRouter

from devops_ai.api.routes import auth, health, incidents, jobs, knowledge, metrics

v1_router = APIRouter(prefix="/api/v1")
v1_router.include_router(health.router)
v1_router.include_router(auth.router)
v1_router.include_router(jobs.router)
v1_router.include_router(metrics.router)
v1_router.include_router(incidents.router)
v1_router.include_router(knowledge.router)
