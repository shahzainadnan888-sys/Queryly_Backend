"""Password hashing and strength policy.

Hashing uses Argon2id — the algorithm recommended by OWASP for new
applications — through a single module-level hasher so every call site shares
the same tuned parameters.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Final

from argon2 import PasswordHasher
from argon2.exceptions import (
    HashingError,
    InvalidHashError,
    VerificationError,
    VerifyMismatchError,
)
from argon2.low_level import Type

from app.core.constants import (
    ARGON2_HASH_LENGTH,
    ARGON2_MEMORY_COST_KIB,
    ARGON2_PARALLELISM,
    ARGON2_SALT_LENGTH,
    ARGON2_TIME_COST,
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
)
from app.core.exceptions import WeakPasswordError
from app.core.logging import get_logger

log = get_logger(__name__)

_hasher: Final[PasswordHasher] = PasswordHasher(
    time_cost=ARGON2_TIME_COST,
    memory_cost=ARGON2_MEMORY_COST_KIB,
    parallelism=ARGON2_PARALLELISM,
    hash_len=ARGON2_HASH_LENGTH,
    salt_len=ARGON2_SALT_LENGTH,
    type=Type.ID,
)

_UPPERCASE_RE: Final[re.Pattern[str]] = re.compile(r"[A-Z]")
_LOWERCASE_RE: Final[re.Pattern[str]] = re.compile(r"[a-z]")
_DIGIT_RE: Final[re.Pattern[str]] = re.compile(r"[0-9]")
_SPECIAL_RE: Final[re.Pattern[str]] = re.compile(r"[^A-Za-z0-9]")

#: A dummy hash used to keep sign-in timing constant for unknown accounts.
_DUMMY_HASH: Final[str] = _hasher.hash("queryly-timing-equaliser")

#: Passwords rejected outright regardless of their character classes.
_FORBIDDEN_PASSWORDS: Final[frozenset[str]] = frozenset(
    {
        "password",
        "password1",
        "password123",
        "passw0rd",
        "qwerty123",
        "admin123",
        "welcome1",
        "letmein1",
        "iloveyou",
        "changeme",
        "queryly123",
    }
)


@dataclass(frozen=True, slots=True)
class PasswordStrength:
    """Outcome of evaluating a candidate password.

    Attributes:
        valid: Whether the password satisfies every rule.
        failures: Human-readable descriptions of the rules that failed.
    """

    valid: bool
    failures: tuple[str, ...] = field(default=())

    def as_details(self) -> list[dict[str, str]]:
        """Return the failures in the error-envelope ``details`` shape."""
        return [
            {"field": "password", "message": failure, "type": "weak_password"}
            for failure in self.failures
        ]


def check_password_strength(password: str) -> PasswordStrength:
    """Evaluate a password against the strength policy.

    The policy requires at least eight characters and one character from each
    of the four classes: uppercase, lowercase, digit and special.

    Args:
        password: Candidate password in clear text.

    Returns:
        The evaluation result, listing every rule that failed.
    """
    failures: list[str] = []

    if len(password) < PASSWORD_MIN_LENGTH:
        failures.append(f"Must be at least {PASSWORD_MIN_LENGTH} characters long.")
    if len(password) > PASSWORD_MAX_LENGTH:
        failures.append(f"Must be at most {PASSWORD_MAX_LENGTH} characters long.")
    if not _UPPERCASE_RE.search(password):
        failures.append("Must contain an uppercase letter.")
    if not _LOWERCASE_RE.search(password):
        failures.append("Must contain a lowercase letter.")
    if not _DIGIT_RE.search(password):
        failures.append("Must contain a number.")
    if not _SPECIAL_RE.search(password):
        failures.append("Must contain a special character.")
    if password.strip() != password:
        failures.append("Must not start or end with whitespace.")
    if _normalise(password) in _FORBIDDEN_PASSWORDS:
        failures.append("Must not be a commonly used password.")

    return PasswordStrength(valid=not failures, failures=tuple(failures))


def validate_password_strength(password: str) -> str:
    """Return ``password`` when it satisfies the policy, else raise.

    Args:
        password: Candidate password in clear text.

    Returns:
        The unchanged password.

    Raises:
        WeakPasswordError: If any policy rule fails.
    """
    strength = check_password_strength(password)
    if not strength.valid:
        raise WeakPasswordError(details=strength.as_details())
    return password


def hash_password(password: str) -> str:
    """Return the Argon2id digest of ``password``.

    Args:
        password: Clear-text password.

    Returns:
        The encoded digest, including algorithm parameters and salt.

    Raises:
        WeakPasswordError: If the password is empty.
        HashingError: If the underlying Argon2 call fails.
    """
    if not password:
        raise WeakPasswordError("A password is required.")
    return _hasher.hash(password)


def verify_password(password: str, hashed_password: str | None) -> bool:
    """Return whether ``password`` matches ``hashed_password``.

    When no digest is supplied the comparison still runs against a dummy hash,
    so an unknown account costs the same time as a known one and cannot be
    identified by measuring the response.

    Args:
        password: Clear-text password supplied by the caller.
        hashed_password: Stored digest, or ``None`` when the account is unknown.

    Returns:
        ``True`` only when a real digest was supplied and it matches.
    """
    digest = hashed_password or _DUMMY_HASH
    try:
        _hasher.verify(digest, password)
    except VerifyMismatchError:
        return False
    except (InvalidHashError, VerificationError) as exc:
        log.warning("Password verification failed on a malformed digest: {}", type(exc).__name__)
        return False
    except HashingError as exc:  # pragma: no cover - argon2 backend failure
        log.opt(exception=exc).error("Argon2 backend error during verification")
        return False
    return hashed_password is not None


def needs_rehash(hashed_password: str) -> bool:
    """Return whether a stored digest was made with outdated parameters.

    Args:
        hashed_password: Stored digest.

    Returns:
        ``True`` when the digest should be recomputed after the next successful
        sign-in, for example after the cost parameters were raised.
    """
    try:
        return _hasher.check_needs_rehash(hashed_password)
    except (InvalidHashError, VerificationError):
        return True


def _normalise(password: str) -> str:
    """Return a case-folded, accent-stripped form used for deny-list checks."""
    decomposed = unicodedata.normalize("NFKD", password)
    return decomposed.encode("ascii", "ignore").decode("ascii").casefold().strip()


__all__ = [
    "PasswordStrength",
    "check_password_strength",
    "hash_password",
    "needs_rehash",
    "validate_password_strength",
    "verify_password",
]
