# Copyright 2026 Rahul Reddy
# Licensed under the Apache License, Version 2.0
"""FastAPI backend API package for the DevOps AI dashboard."""

from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from fastapi import FastAPI
    from devops_ai.core.config import Settings

__all__ = ["create_app"]


def create_app(settings: Optional["Settings"] = None) -> "FastAPI":
    """Lazily import FastAPI application factory so CLI user commands remain API-optional."""
    from devops_ai.api.app import create_app as _create_app

    return _create_app(settings=settings)
