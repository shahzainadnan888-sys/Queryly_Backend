"""Core infrastructure: configuration, connections, logging and middleware."""

from __future__ import annotations

from app.core.config import Settings, get_settings, settings
from app.core.database import (
    check_database_health,
    close_database,
    db_manager,
    get_db_session,
    init_database,
)
from app.core.logging import get_logger, setup_logging
from app.core.redis import (
    check_redis_health,
    close_redis,
    get_redis,
    init_redis,
    redis_manager,
)

__all__ = [
    "Settings",
    "check_database_health",
    "check_redis_health",
    "close_database",
    "close_redis",
    "db_manager",
    "get_db_session",
    "get_logger",
    "get_redis",
    "get_settings",
    "init_database",
    "init_redis",
    "redis_manager",
    "settings",
    "setup_logging",
]
