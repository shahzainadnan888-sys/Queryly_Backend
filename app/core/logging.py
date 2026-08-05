"""Centralised logging configuration built on Loguru.

Configures a coloured console sink plus daily-rotating file sinks, and routes
every standard-library logger (uvicorn, sqlalchemy, asyncio, ...) through
Loguru so the whole process emits a single, consistent log stream.
"""

from __future__ import annotations

import inspect
import logging
import sys
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Final

import loguru
from loguru import logger

from app.core.config import Settings, settings

#: Request-scoped correlation id, injected into every log record.
request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")

_CONSOLE_FORMAT: Final[str] = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
    "<level>{level: <8}</level> | "
    "<cyan>{extra[request_id]}</cyan> | "
    "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "
    "<level>{message}</level>"
)

_FILE_FORMAT: Final[str] = (
    "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {extra[request_id]} | "
    "{name}:{function}:{line} - {message}"
)

#: Standard-library loggers rerouted through Loguru.
_INTERCEPTED_LOGGERS: Final[tuple[str, ...]] = (
    "uvicorn",
    "uvicorn.access",
    "uvicorn.error",
    "uvicorn.asgi",
    "fastapi",
    "sqlalchemy",
    "sqlalchemy.engine",
    "sqlalchemy.pool",
    "alembic",
    "asyncio",
    "httpx",
    "httpcore",
    "redis",
    "asyncpg",
)

_configured: bool = False


class InterceptHandler(logging.Handler):
    """Forward :mod:`logging` records to Loguru preserving the call site."""

    def emit(self, record: logging.LogRecord) -> None:
        """Re-emit a stdlib record through the Loguru pipeline."""
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame: Any = inspect.currentframe()
        depth = 0
        while frame and (depth == 0 or frame.f_code.co_filename == logging.__file__):
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


def _record_patcher(record: dict[str, Any]) -> None:
    """Stamp every record with the request id bound to the current context."""
    record["extra"]["request_id"] = request_id_ctx.get()


def _ensure_log_dir(log_dir: Path) -> Path:
    """Create the log directory if needed and return it."""
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def setup_logging(config: Settings | None = None) -> None:
    """Configure all logging sinks.

    Safe to call more than once; subsequent calls are ignored so that reload
    cycles do not stack duplicate sinks.

    Args:
        config: Settings instance to read logging options from. Defaults to
            the global settings singleton.
    """
    global _configured
    if _configured:
        return

    config = config or settings

    logger.remove()
    # Loguru types the patcher against its own Record TypedDict; the function
    # takes exactly that mapping under a plain annotation.
    logger.configure(patcher=_record_patcher)  # type: ignore[arg-type]

    logger.add(
        sys.stdout,
        level=config.LOG_LEVEL,
        format=_CONSOLE_FORMAT,
        colorize=True,
        backtrace=config.DEBUG,
        diagnose=config.DEBUG,
        enqueue=True,
    )

    if config.LOG_TO_FILE:
        log_dir = _ensure_log_dir(config.LOG_DIR)
        common: dict[str, Any] = {
            "format": _FILE_FORMAT,
            "rotation": config.LOG_ROTATION,
            "retention": config.LOG_RETENTION,
            "compression": config.LOG_COMPRESSION,
            "serialize": config.LOG_SERIALIZE,
            "encoding": "utf-8",
            "enqueue": True,
            "backtrace": True,
            "diagnose": config.DEBUG,
        }
        logger.add(log_dir / "queryly_{time:YYYY-MM-DD}.log", level=config.LOG_LEVEL, **common)
        logger.add(log_dir / "errors_{time:YYYY-MM-DD}.log", level="ERROR", **common)

    logging.basicConfig(handlers=[InterceptHandler()], level=0, force=True)
    for name in _INTERCEPTED_LOGGERS:
        std_logger = logging.getLogger(name)
        std_logger.handlers = [InterceptHandler()]
        std_logger.propagate = False

    logging.getLogger("uvicorn.access").disabled = True

    _configured = True
    logger.debug(
        "Logging configured (level={}, file_sink={})", config.LOG_LEVEL, config.LOG_TO_FILE
    )


def get_logger(name: str | None = None, **context: Any) -> loguru.Logger:
    """Return a Loguru logger bound to a name and optional static context.

    Args:
        name: Logical logger name, usually ``__name__``.
        **context: Extra key/value pairs bound to every emitted record.

    Returns:
        A bound Loguru logger instance.
    """
    bindings: dict[str, Any] = dict(context)
    if name:
        bindings["logger_name"] = name
    return logger.bind(**bindings)


def bind_request_id(request_id: str) -> None:
    """Set the request id used by log records on the current context."""
    request_id_ctx.set(request_id)


def get_request_id() -> str:
    """Return the request id bound to the current context."""
    return request_id_ctx.get()


__all__ = [
    "InterceptHandler",
    "bind_request_id",
    "get_logger",
    "get_request_id",
    "logger",
    "request_id_ctx",
    "setup_logging",
]
