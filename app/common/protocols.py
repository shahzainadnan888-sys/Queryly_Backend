"""Structural interfaces shared across layers.

Protocols keep the layers decoupled: services depend on these shapes rather
than on concrete repository or manager implementations.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class HealthCheckable(Protocol):
    """A component able to report its own health."""

    async def ping(self) -> bool:
        """Return ``True`` when the component answers a liveness probe."""
        ...

    async def health(self) -> dict[str, Any]:
        """Return a structured health report for the component."""
        ...


@runtime_checkable
class Lifecycle(Protocol):
    """A component with explicit startup and shutdown phases."""

    async def connect(self) -> None:
        """Acquire the resources needed by the component."""
        ...

    async def disconnect(self) -> None:
        """Release every resource held by the component."""
        ...


__all__ = ["HealthCheckable", "Lifecycle"]
