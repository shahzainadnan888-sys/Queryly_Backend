"""Verify connectivity to PostgreSQL and Redis without starting the API.

Usage::

    uv run python scripts/check_connections.py

Exits with status ``0`` when every dependency is reachable, ``1`` otherwise.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# The project is not installed as a package, so the repository root must be on
# the import path when this file is executed directly.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings  # noqa: E402
from app.core.database import close_database, db_manager, init_database  # noqa: E402
from app.core.logging import setup_logging  # noqa: E402
from app.core.redis import close_redis, init_redis, redis_manager  # noqa: E402

_OK = "OK"
_FAIL = "FAIL"


async def _probe(name: str, connect, manager) -> bool:  # type: ignore[no-untyped-def]
    """Connect to a dependency, ping it and report the outcome.

    Args:
        name: Human-readable component name.
        connect: Coroutine function establishing the connection.
        manager: Manager exposing an async ``health()`` method.

    Returns:
        ``True`` when the component answered successfully.
    """
    try:
        await connect()
        report = await manager.health()
    except Exception as exc:  # noqa: BLE001 - diagnostics must report, not crash
        print(f"[{_FAIL}] {name}: {type(exc).__name__}: {exc}")
        return False

    healthy = bool(report.get("healthy"))
    status = _OK if healthy else _FAIL
    print(f"[{status}] {name}: host={report.get('host')} latency={report.get('latency_ms')}ms")
    return healthy


async def main() -> int:
    """Run every connectivity probe and return the process exit code."""
    setup_logging(settings)
    print(f"Queryly connectivity check — environment: {settings.APP_ENV.value}\n")

    database_ok = await _probe("PostgreSQL", init_database, db_manager)
    redis_ok = await _probe("Redis", init_redis, redis_manager)

    await close_redis()
    await close_database()

    healthy = database_ok and redis_ok
    print("\nAll dependencies reachable." if healthy else "\nOne or more dependencies failed.")
    return 0 if database_ok and redis_ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
