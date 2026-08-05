"""Recognising the devices an account signs in from.

A login alert is only useful if it is rare. Sending one on every sign-in trains
people to ignore it, which is worse than not sending it at all — so a device is
remembered for ninety days and only an unfamiliar one raises an alert.

**The fingerprint is a digest of the user agent and the network the request
came from**, not of the address itself. A phone moving between cell towers
changes address constantly while remaining the same device, and alerting on
every hop would be exactly the noise this avoids. Narrowing to the /24 (or /48
for IPv6) keeps a genuine change of network alerting while a reallocation
within one does not.

This is a heuristic, and it is deliberately a cheap one. It is a prompt to look,
not an authentication decision — nothing is granted or refused on the strength
of it.
"""

from __future__ import annotations

import ipaddress
import re
import uuid
from dataclasses import dataclass
from typing import Final

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.core.constants import DEVICE_NAMESPACE, DEVICE_TTL_SECONDS
from app.core.security import hash_value
from app.services.base import BaseService

#: Browsers, most specific first. Edge reports itself as Chrome and Chrome
#: reports itself as Safari, so order is what makes this work at all.
_BROWSERS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("Edge", re.compile(r"Edg(?:e|A|iOS)?/([\d.]+)")),
    ("Opera", re.compile(r"OPR/([\d.]+)")),
    ("Samsung Internet", re.compile(r"SamsungBrowser/([\d.]+)")),
    ("Firefox", re.compile(r"Firefox/([\d.]+)")),
    ("Chrome", re.compile(r"Chrome/([\d.]+)")),
    ("Safari", re.compile(r"Version/([\d.]+).*Safari")),
)

#: Operating systems, again most specific first — Android identifies as Linux.
_SYSTEMS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("Android", re.compile(r"Android ([\d.]+)")),
    ("iOS", re.compile(r"(?:iPhone|iPad).*OS ([\d_]+)")),
    ("macOS", re.compile(r"Mac OS X ([\d_]+)")),
    ("Windows", re.compile(r"Windows NT ([\d.]+)")),
    ("Linux", re.compile(r"(Linux)")),
)

#: Windows NT versions do not resemble the names people know them by.
_WINDOWS_NAMES: Final[dict[str, str]] = {"10.0": "10 or 11", "6.3": "8.1", "6.1": "7"}


@dataclass(frozen=True, slots=True)
class DeviceInfo:
    """What could be worked out about the client that made a request.

    Attributes:
        fingerprint: Stable digest identifying this device and network.
        browser: Browser name and major version, best effort.
        operating_system: Operating system and version, best effort.
        ip_address: Address the request came from, when it is known.
        raw_user_agent: The header as received, truncated.
    """

    fingerprint: str
    browser: str
    operating_system: str
    ip_address: str | None
    raw_user_agent: str


class DeviceService(BaseService):
    """Remembers which devices an account has signed in from."""

    def __init__(self, *, cache: Redis | None = None, config: Settings | None = None) -> None:
        """Bind the cache that holds the seen-device set.

        Args:
            cache: Redis client. Without one, every sign-in looks unfamiliar,
                so the service reports "known" instead — an alert on every
                sign-in is worse than none, and the cache being down is not
                evidence about the device.
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(cache=cache, config=config)

    async def inspect(
        self, *, user_id: uuid.UUID, user_agent: str | None, ip_address: str | None
    ) -> tuple[DeviceInfo, bool]:
        """Describe the client and say whether it has been seen before.

        Args:
            user_id: Account signing in.
            user_agent: The ``User-Agent`` header.
            ip_address: Address the request came from.

        Returns:
            What was worked out, and whether this device is already known.
        """
        info = describe(user_agent, ip_address)
        known = await self._remember(user_id, info.fingerprint)
        return info, known

    async def _remember(self, user_id: uuid.UUID, fingerprint: str) -> bool:
        """Record a device and report whether it was already recorded.

        Args:
            user_id: Account signing in.
            fingerprint: Digest identifying the device.

        Returns:
            ``True`` when the device was already known. Also ``True`` when the
            cache is unavailable: an outage is not evidence that somebody is
            signing in from somewhere new, and treating it as such would email
            every user every time Redis restarted.
        """
        if not self.has_cache:
            return True

        key = f"{self.settings.REDIS_KEY_PREFIX}:{DEVICE_NAMESPACE}:{user_id}"
        try:
            # SADD returns 1 when the member is new to the set.
            added = await self.cache.sadd(key, fingerprint)
            await self.cache.expire(key, DEVICE_TTL_SECONDS)
            return not added
        except (RedisError, OSError):
            self.log.debug("Device memory unavailable; treating sign-in as familiar")
            return True

    async def forget(self, user_id: uuid.UUID) -> None:
        """Forget every device an account is known from.

        Called when a password changes: the next sign-in on each device should
        alert, because the person who changed it wants to know if somebody else
        gets back in.

        Args:
            user_id: Account whose devices are forgotten.
        """
        if not self.has_cache:
            return
        try:
            await self.cache.delete(
                f"{self.settings.REDIS_KEY_PREFIX}:{DEVICE_NAMESPACE}:{user_id}"
            )
        except (RedisError, OSError):
            self.log.debug("Could not clear device memory for account {}", user_id)


def describe(user_agent: str | None, ip_address: str | None) -> DeviceInfo:
    """Work out what client made a request.

    Args:
        user_agent: The ``User-Agent`` header, if any.
        ip_address: Address the request came from, if known.

    Returns:
        The parsed description and its fingerprint.
    """
    agent = (user_agent or "").strip()
    browser = _match(agent, _BROWSERS) or "Unknown browser"
    system = _match(agent, _SYSTEMS, windows=True) or "Unknown system"

    # The network, not the address: see the module docstring.
    network = _network(ip_address)
    fingerprint = hash_value(f"{browser}|{system}|{network}")

    return DeviceInfo(
        fingerprint=fingerprint,
        browser=browser,
        operating_system=system,
        ip_address=ip_address,
        raw_user_agent=agent[:400],
    )


def _match(
    agent: str, patterns: tuple[tuple[str, re.Pattern[str]], ...], *, windows: bool = False
) -> str | None:
    """Return the first matching name and version from a pattern table."""
    for name, pattern in patterns:
        found = pattern.search(agent)
        if not found:
            continue
        version = found.group(1).replace("_", ".")
        if name == "Linux":
            return "Linux"
        if windows and name == "Windows":
            return f"Windows {_WINDOWS_NAMES.get(version, version)}"
        # Major version only. A patch release is not a different device, and
        # including it would alert on every browser update.
        return f"{name} {version.split('.')[0]}"
    return None


def _network(ip_address: str | None) -> str:
    """Reduce an address to the network it sits in.

    Args:
        ip_address: The address, if known.

    Returns:
        The /24 for IPv4 or /48 for IPv6, or ``"unknown"``.
    """
    if not ip_address:
        return "unknown"
    try:
        parsed = ipaddress.ip_address(ip_address)
    except ValueError:
        return "unknown"

    prefix = 24 if parsed.version == 4 else 48
    return str(ipaddress.ip_network(f"{parsed}/{prefix}", strict=False))


__all__ = ["DeviceInfo", "DeviceService", "describe"]
