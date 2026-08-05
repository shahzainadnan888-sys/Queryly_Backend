"""Background housekeeping.

Five jobs keep the deployment from slowly filling up: abandoned conversations,
expired provider-cache rows, aged search history, rotated log files, and
orphaned uploads. None of them is urgent, none should ever block a request, and
each is safe to run twice — which is what lets them run from FastAPI's
``BackgroundTasks`` after a response has already been sent.

Three rules hold for every job here:

* **Deletes are batched.** A cleanup that removes half a million rows in one
  statement holds a write transaction open long enough to matter to live
  traffic; a bounded batch does not.
* **Failures are contained.** A job that raises records the failure and lets
  the others run. Housekeeping that stops at the first problem stops running
  altogether within a week.
* **Only one worker runs a job at a time.** A Redis lock keeps four workers
  from deleting the same rows four times over.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, settings
from app.core.constants import (
    AVATAR_FOLDER,
    MAINTENANCE_BATCH_SIZE,
    MAINTENANCE_LOCK_NAMESPACE,
    MAINTENANCE_LOCK_TTL_SECONDS,
    MaintenanceTask,
)
from app.core.logging import get_logger
from app.core.redis import redis_manager
from app.models.conversation import Conversation
from app.models.message import Message
from app.models.search_history import SearchHistory
from app.models.user import User
from app.repositories.business_search_repository import BusinessSearchRepository
from app.repositories.location_cache_repository import LocationCacheRepository
from app.services.metrics_service import MetricsService, metrics

log = get_logger(__name__)

#: File suffixes the log cleanup is willing to delete. Anything else in the log
#: directory belongs to someone else and is left alone.
_LOG_SUFFIXES: Final[tuple[str, ...]] = (".log", ".log.zip", ".log.gz", ".zip", ".gz")

#: Sub-directories under the media root that hold working files rather than
#: content someone uploaded on purpose.
_TEMP_DIRECTORIES: Final[tuple[str, ...]] = ("tmp", "temp", "uploads")


@dataclass(slots=True)
class TaskOutcome:
    """What one cleanup job did.

    Attributes:
        task: Which job ran.
        removed: Rows or files it deleted.
        duration_ms: How long it took.
        skipped: Whether it was skipped, and why.
        error: Error type name when the job failed.
    """

    task: MaintenanceTask
    removed: int = 0
    duration_ms: float = 0.0
    skipped: str | None = None
    error: str | None = None

    @property
    def succeeded(self) -> bool:
        """Whether the job completed without raising."""
        return self.error is None

    def snapshot(self) -> dict[str, Any]:
        """Return the outcome as plain data."""
        return {
            "task": self.task.value,
            "removed": self.removed,
            "duration_ms": round(self.duration_ms, 2),
            "skipped": self.skipped,
            "error": self.error,
        }


@dataclass(slots=True)
class MaintenanceReport:
    """The result of a maintenance run."""

    outcomes: list[TaskOutcome] = field(default_factory=list)

    @property
    def removed(self) -> int:
        """Total rows and files deleted across every job."""
        return sum(outcome.removed for outcome in self.outcomes)

    @property
    def failed(self) -> list[TaskOutcome]:
        """Jobs that raised."""
        return [outcome for outcome in self.outcomes if not outcome.succeeded]

    def snapshot(self) -> dict[str, Any]:
        """Return the report as plain data."""
        return {
            "removed": self.removed,
            "tasks": [outcome.snapshot() for outcome in self.outcomes],
            "failed": [outcome.task.value for outcome in self.failed],
        }


class MaintenanceService:
    """Runs the housekeeping jobs that keep storage bounded."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        config: Settings | None = None,
        recorder: MetricsService | None = None,
    ) -> None:
        """Bind the service to a session of its own.

        Args:
            session: Session the cleanups run in. It must not be a request's
                session: these jobs run after the response has been sent.
            config: Settings instance. Defaults to the global singleton.
            recorder: Metrics registry receiving the run counters.
        """
        self.session = session
        self.settings = config or settings
        self.metrics = recorder or metrics
        self.log = log

    # ------------------------------------------------------------------
    # Orchestration
    # ------------------------------------------------------------------
    async def run(self, tasks: list[MaintenanceTask] | None = None) -> MaintenanceReport:
        """Run the requested jobs, or all of them.

        Args:
            tasks: Jobs to run. ``None`` runs every job.

        Returns:
            A report describing what each job did, including failures.
        """
        selected = tasks or list(MaintenanceTask)
        report = MaintenanceReport()
        for task in selected:
            report.outcomes.append(await self._run_one(task))

        self.log.info(
            "Maintenance finished: {} item(s) removed across {} task(s), {} failed",
            report.removed,
            len(report.outcomes),
            len(report.failed),
        )
        return report

    async def _run_one(self, task: MaintenanceTask) -> TaskOutcome:
        """Run one job under a lock, converting any failure into an outcome."""
        started = time.perf_counter()
        lock_key = f"{self.settings.REDIS_KEY_PREFIX}:{MAINTENANCE_LOCK_NAMESPACE}:{task.value}"

        if not await redis_manager.acquire_flag(lock_key, ttl_seconds=MAINTENANCE_LOCK_TTL_SECONDS):
            self.log.debug("Skipping {}: another worker holds the lock", task.value)
            return TaskOutcome(task=task, skipped="another worker is running it")

        runners = {
            MaintenanceTask.CONVERSATIONS: self.cleanup_conversations,
            MaintenanceTask.EXPIRED_CACHE: self.cleanup_expired_cache,
            MaintenanceTask.SEARCH_HISTORY: self.cleanup_search_history,
            MaintenanceTask.LOGS: self.cleanup_logs,
            MaintenanceTask.TEMPORARY_FILES: self.cleanup_temporary_files,
        }

        try:
            removed = await runners[task]()
            outcome = TaskOutcome(task=task, removed=removed)
        except (SQLAlchemyError, OSError) as exc:
            await self._rollback()
            self.log.opt(exception=exc).error("Maintenance task {} failed", task.value)
            outcome = TaskOutcome(task=task, error=type(exc).__name__)
        except Exception as exc:
            # One bad job must not stop the rest of the housekeeping.
            await self._rollback()
            self.log.opt(exception=exc).error("Maintenance task {} failed", task.value)
            outcome = TaskOutcome(task=task, error=type(exc).__name__)
        finally:
            await redis_manager.release_flag(lock_key)

        outcome.duration_ms = (time.perf_counter() - started) * 1000
        self.metrics.record_task(
            task.value,
            duration_ms=outcome.duration_ms,
            items=outcome.removed,
            failed=not outcome.succeeded,
        )
        if outcome.succeeded and outcome.removed:
            self.log.info(
                "Maintenance {} removed {} item(s) in {:.0f}ms",
                task.value,
                outcome.removed,
                outcome.duration_ms,
            )
        return outcome

    async def _rollback(self) -> None:
        """Roll the session back after a failed job so the next one is clean."""
        try:
            await self.session.rollback()
        except SQLAlchemyError as exc:
            self.log.debug("Rollback after a failed maintenance task raised {}", type(exc).__name__)

    # ------------------------------------------------------------------
    # Jobs
    # ------------------------------------------------------------------
    async def cleanup_conversations(self) -> int:
        """Remove abandoned and, if configured, aged-out conversations.

        A thread with no messages is a draft the user never sent; after a day
        it is noise. Conversations that *do* have messages are a user's own
        transcript and are only removed when a retention period is configured,
        which it is not by default.

        Returns:
            The number of conversations deleted.
        """
        now = datetime.now(UTC)
        empty_before = now - timedelta(hours=self.settings.EMPTY_CONVERSATION_RETENTION_HOURS)

        message_exists = (
            select(func.count())
            .select_from(Message)
            .where(Message.conversation_id == Conversation.id)
            .correlate(Conversation)
            .scalar_subquery()
        )
        conditions = [and_(Conversation.created_at < empty_before, message_exists == 0)]

        if self.settings.CONVERSATION_RETENTION_DAYS > 0:
            stale_before = now - timedelta(days=self.settings.CONVERSATION_RETENTION_DAYS)
            conditions.append(
                or_(
                    Conversation.last_message_at < stale_before,
                    and_(
                        Conversation.last_message_at.is_(None),
                        Conversation.created_at < stale_before,
                    ),
                )
            )

        return await self._delete_in_batches(Conversation, or_(*conditions))

    async def cleanup_expired_cache(self) -> int:
        """Delete provider-cache rows whose payloads have expired.

        Redis expires its own keys; these are the durable rows that back the
        geocoding and nearby caches, and nothing else deletes them.

        Returns:
            The number of rows deleted.
        """
        removed = 0
        removed += await LocationCacheRepository(self.session).purge_expired()
        removed += await BusinessSearchRepository(self.session).purge_expired()
        await self.session.commit()
        return removed

    async def cleanup_search_history(self) -> int:
        """Delete search history older than the retention period.

        Returns:
            The number of entries deleted, or ``0`` when retention is disabled.
        """
        if self.settings.SEARCH_HISTORY_RETENTION_DAYS <= 0:
            return 0
        cutoff = datetime.now(UTC) - timedelta(days=self.settings.SEARCH_HISTORY_RETENTION_DAYS)
        return await self._delete_in_batches(SearchHistory, SearchHistory.created_at < cutoff)

    async def cleanup_logs(self) -> int:
        """Delete rotated log files older than the retention period.

        Loguru rotates and compresses on its own schedule; this catches what a
        crash, a container restart or a changed rotation policy left behind.

        Returns:
            The number of files deleted.
        """
        if self.settings.LOG_RETENTION_DAYS <= 0:
            return 0
        cutoff = time.time() - self.settings.LOG_RETENTION_DAYS * 86_400
        return self._delete_files_older_than(self.settings.LOG_DIR, cutoff, _LOG_SUFFIXES)

    async def cleanup_temporary_files(self) -> int:
        """Delete stale working files and uploads nothing points at.

        An upload that was interrupted, or a picture replaced by a newer one,
        leaves a file on disk that no row references. Those are removed once
        they are older than the retention window, which keeps a live upload
        from being deleted out from under the request that is writing it.

        Returns:
            The number of files deleted.
        """
        cutoff = time.time() - self.settings.TEMP_FILE_RETENTION_HOURS * 3_600
        removed = 0

        for name in _TEMP_DIRECTORIES:
            removed += self._delete_files_older_than(self.settings.MEDIA_ROOT / name, cutoff, None)

        removed += await self._delete_orphaned_avatars(cutoff)
        return removed

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    async def _delete_in_batches(self, model: Any, condition: Any) -> int:
        """Delete matching rows in bounded batches.

        Args:
            model: Mapped class to delete from.
            condition: SQL condition selecting the rows.

        Returns:
            The total number of rows deleted.
        """
        removed = 0
        while True:
            ids = (
                (
                    await self.session.execute(
                        select(model.id).where(condition).limit(MAINTENANCE_BATCH_SIZE)
                    )
                )
                .scalars()
                .all()
            )
            if not ids:
                break

            result = await self.session.execute(
                delete(model).where(model.id.in_(ids)).execution_options(synchronize_session=False)
            )
            await self.session.commit()
            deleted = int(getattr(result, "rowcount", 0) or 0)
            removed += deleted
            if deleted < MAINTENANCE_BATCH_SIZE:
                break
        return removed

    def _delete_files_older_than(
        self, directory: Path, cutoff: float, suffixes: tuple[str, ...] | None
    ) -> int:
        """Delete files in a directory last modified before ``cutoff``.

        Args:
            directory: Directory to sweep. A missing one is not an error.
            cutoff: Unix timestamp; files older than this are removed.
            suffixes: Names must end with one of these. ``None`` accepts any.

        Returns:
            The number of files deleted.
        """
        if not directory.exists() or not directory.is_dir():
            return 0

        removed = 0
        for path in directory.iterdir():
            if not path.is_file():
                continue
            if suffixes is not None and not path.name.endswith(suffixes):
                continue
            try:
                if path.stat().st_mtime >= cutoff:
                    continue
                path.unlink()
            except OSError as exc:  # another process may have taken it first
                self.log.debug("Could not delete {}: {}", path, type(exc).__name__)
                continue
            removed += 1
        return removed

    async def _delete_orphaned_avatars(self, cutoff: float) -> int:
        """Delete profile pictures no account references any more."""
        directory = self.settings.MEDIA_ROOT / AVATAR_FOLDER
        if not directory.exists() or not directory.is_dir():
            return 0

        referenced = {
            key
            for key in (
                await self.session.execute(
                    select(User.profile_picture).where(User.profile_picture.is_not(None))
                )
            ).scalars()
            if key
        }
        referenced_names = {Path(key).name for key in referenced}

        removed = 0
        for path in directory.iterdir():
            if not path.is_file() or path.name in referenced_names:
                continue
            try:
                if path.stat().st_mtime >= cutoff:
                    continue
                path.unlink()
            except OSError as exc:
                self.log.debug("Could not delete {}: {}", path, type(exc).__name__)
                continue
            removed += 1
        return removed


__all__ = ["MaintenanceReport", "MaintenanceService", "TaskOutcome"]
