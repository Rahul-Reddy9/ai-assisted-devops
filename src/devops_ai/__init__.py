# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""DevOps AI: Unified AI-Assisted DevOps Framework."""

from devops_ai.core.config import configure_prometheus_multiproc_env

__version__ = "0.1.0"

# Ensure PROMETHEUS_MULTIPROC_DIR is configured prior to any prometheus_client imports.
configure_prometheus_multiproc_env()
