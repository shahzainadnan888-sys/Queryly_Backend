"""Queryly backend application package."""

from __future__ import annotations

#: Runtime version of the service. This is the source of truth: the runtime
#: image carries the ``app`` package but not ``pyproject.toml``, so package
#: metadata is unavailable in production. ``tests`` assert the two agree.
__version__ = "1.0.0"
__all__ = ["__version__"]
