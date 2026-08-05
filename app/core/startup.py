"""Startup checks and shutdown ordering.

Two questions are answered here, and they are not the same question.

**Is this configuration coherent?** Checked *before* anything connects, because
a production deployment with a development secret, an unreachable log directory
or a cache disabled by accident should be visible in the first ten lines of the
log rather than discovered from a support ticket. In production a fatal finding
stops the process; elsewhere it is a warning, because a developer running
without a Groq key is not misconfigured, just not using chat today.

**Is each dependency reachable?** Checked as each one connects, and never fatal.
A database that is briefly down should leave the service up and reporting itself
degraded through ``/health`` — an orchestrator can tell those apart, and a crash
loop helps nobody.

Shutdown runs in the reverse order of startup: upstream clients first so no new
work is issued, then the datastores, so nothing tries to record the result of a
call into a connection that has already gone.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Final

from app.core.config import AppEnv, Settings
from app.core.logging import get_logger

log = get_logger(__name__)

#: Secrets that ship in the example file and must never reach production.
_PLACEHOLDER_SECRETS: Final[frozenset[str]] = frozenset(
    {
        "change-me-to-a-long-random-value-of-32-chars-or-more",
        "changeme",
        "secret",
        "development",
    }
)

#: Contact placeholder in the example User-Agent. Nominatim's usage policy asks
#: for a real address, and blocks clients it cannot contact.
_PLACEHOLDER_CONTACT: Final[str] = "contact@example.com"


class CheckLevel(StrEnum):
    """How much a failed check matters."""

    FATAL = "fatal"
    WARNING = "warning"
    INFO = "info"


@dataclass(frozen=True, slots=True)
class CheckResult:
    """One configuration finding.

    Attributes:
        name: Short identifier for the check.
        level: How much it matters in this environment.
        message: What is wrong, and what to do about it.
    """

    name: str
    level: CheckLevel
    message: str


@dataclass(slots=True)
class StartupReport:
    """Everything the configuration checks found."""

    results: list[CheckResult] = field(default_factory=list)

    @property
    def fatal(self) -> list[CheckResult]:
        """Findings that must stop a production start."""
        return [result for result in self.results if result.level is CheckLevel.FATAL]

    @property
    def warnings(self) -> list[CheckResult]:
        """Findings worth logging but not worth refusing to start over."""
        return [result for result in self.results if result.level is CheckLevel.WARNING]

    @property
    def ok(self) -> bool:
        """Whether nothing fatal was found."""
        return not self.fatal


def check_configuration(config: Settings) -> StartupReport:
    """Inspect the configuration for mistakes that only bite in production.

    Nothing here touches the network: these are questions answerable from the
    settings alone, which is what lets them run before the first connection is
    attempted.

    Args:
        config: The settings the process started with.

    Returns:
        Every finding, with the severity appropriate to this environment.
    """
    production = config.APP_ENV is AppEnv.PRODUCTION
    fatal_in_production = CheckLevel.FATAL if production else CheckLevel.WARNING
    report = StartupReport()

    if config.jwt_signing_key.strip().lower() in _PLACEHOLDER_SECRETS:
        report.results.append(
            CheckResult(
                name="signing_key",
                level=CheckLevel.FATAL,
                message=(
                    "The JWT signing key is still the example value. Generate one with "
                    "`openssl rand -base64 48` and set SECRET_KEY or JWT_SECRET."
                ),
            )
        )

    if production and config.DEBUG:
        report.results.append(
            CheckResult(
                name="debug",
                level=CheckLevel.FATAL,
                message="DEBUG is on in production; tracebacks would reach clients.",
            )
        )

    if production and "*" in config.CORS_ORIGINS:
        report.results.append(
            CheckResult(
                name="cors",
                level=fatal_in_production,
                message=(
                    "CORS_ORIGINS is '*' in production. Name the origins that may call "
                    "this API; credentials are refused while it is a wildcard."
                ),
            )
        )

    if production and "*" in config.ALLOWED_HOSTS:
        report.results.append(
            CheckResult(
                name="allowed_hosts",
                level=CheckLevel.WARNING,
                message=("ALLOWED_HOSTS is '*' in production, so Host-header filtering is off."),
            )
        )

    if not config.RATE_LIMIT_ENABLED:
        report.results.append(
            CheckResult(
                name="rate_limit",
                level=fatal_in_production,
                message="Rate limiting is disabled; upstream spend is unbounded.",
            )
        )

    if not config.CACHE_ENABLED:
        report.results.append(
            CheckResult(
                name="cache",
                level=CheckLevel.WARNING,
                message="Caching is disabled; every read will reach the database.",
            )
        )

    if config.maps_enabled and _PLACEHOLDER_CONTACT in config.USER_AGENT:
        report.results.append(
            CheckResult(
                name="user_agent",
                level=fatal_in_production,
                message=(
                    "USER_AGENT still carries the example contact address. Nominatim's "
                    "usage policy requires a real one and blocks clients without it."
                ),
            )
        )

    if not config.ai_enabled:
        report.results.append(
            CheckResult(
                name="ai_provider",
                level=CheckLevel.INFO,
                message="No GROQ_API_KEY is set; chat and search answers are unavailable.",
            )
        )

    if not config.search_enabled:
        report.results.append(
            CheckResult(
                name="search_provider",
                level=CheckLevel.INFO,
                message="No SEARCH_API_KEY is set; the assistant cannot consult the web.",
            )
        )

    report.results.extend(_check_writable_paths(config))
    return report


def _check_writable_paths(config: Settings) -> list[CheckResult]:
    """Return findings for directories the process must be able to write.

    A log directory that cannot be created is worth knowing at startup rather
    than at the first rotation, which is typically at midnight and unattended.
    """
    findings: list[CheckResult] = []
    for name, path in (("log_dir", config.LOG_DIR), ("media_root", config.MEDIA_ROOT)):
        if not _is_writable(path):
            findings.append(
                CheckResult(
                    name=name,
                    level=CheckLevel.WARNING,
                    message=f"{path} is not writable; uploads or log files will fail.",
                )
            )
    return findings


def _is_writable(path: Path) -> bool:
    """Return whether a directory exists (or can be created) and is writable."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write-probe"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
    except OSError:
        return False
    return True


def log_report(report: StartupReport, config: Settings) -> None:
    """Log every finding at the level that matches its severity.

    Args:
        report: The findings.
        config: Settings, used only to name the environment in the summary.
    """
    for result in report.results:
        if result.level is CheckLevel.FATAL:
            log.error("Configuration [{}]: {}", result.name, result.message)
        elif result.level is CheckLevel.WARNING:
            log.warning("Configuration [{}]: {}", result.name, result.message)
        else:
            log.info("Configuration [{}]: {}", result.name, result.message)

    if report.ok:
        log.info(
            "Configuration checks passed for {} ({} advisory finding(s))",
            config.APP_ENV.value,
            len(report.warnings),
        )


__all__ = [
    "CheckLevel",
    "CheckResult",
    "StartupReport",
    "check_configuration",
    "log_report",
]
