"""Input sanitisation, and where it is *not* the right answer.

Two injection classes matter for this platform, and only one of them is solved
here.

**SQL injection** is solved by the data-access layer, not by scrubbing input.
Every query in this application is a SQLAlchemy construct with bound
parameters, so a value never becomes SQL — a username of ``'; DROP TABLE`` is
stored and compared as that literal string. The one place where user input
selects *structure* rather than a value is sorting and filtering, and there the
repositories match the field name against a declared allow-list before it can
reach a statement. Escaping input on top of that would corrupt legitimate data
while adding no protection.

**Cross-site scripting** is a rendering problem, and this service renders no
HTML: it answers JSON, which browsers do not execute. What it *can* do is
refuse to become a convenient store for someone else's payload, so the helpers
here strip the control characters and HTML-looking fragments that have no place
in a display name or a title, and leave ordinary punctuation alone. A user
called ``O'Brien`` keeps their apostrophe.

The remaining helpers defend this service's own logs, headers and filesystem:
text that reaches a log line must not carry newlines, and a filename derived
from user input must not carry a path.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import PurePosixPath
from typing import Any, Final

from app.utils.strings import normalize_whitespace, strip_control_characters, truncate

#: Fragments that only appear in text meant to be executed somewhere else.
_SCRIPT_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"<\s*script\b[^>]*>.*?<\s*/\s*script\s*>", re.IGNORECASE | re.DOTALL),
    re.compile(r"<\s*/?\s*(script|iframe|object|embed|style|link|meta)\b[^>]*>", re.IGNORECASE),
    re.compile(r"\bon[a-z]+\s*=\s*['\"][^'\"]*['\"]", re.IGNORECASE),
    re.compile(r"javascript\s*:", re.IGNORECASE),
    re.compile(r"data\s*:\s*text/html", re.IGNORECASE),
)

#: Characters that break a log line or an HTTP header if they survive into one.
_LOG_UNSAFE_RE: Final[re.Pattern[str]] = re.compile(r"[\r\n\t\x00-\x1f\x7f]")

#: Characters not allowed in a filename this service writes.
_UNSAFE_FILENAME_RE: Final[re.Pattern[str]] = re.compile(r"[^A-Za-z0-9._-]")

#: Longest sanitised value kept by default.
_DEFAULT_MAX_LENGTH: Final[int] = 1_000


def strip_markup(value: str) -> str:
    """Remove script-like fragments from free text.

    Ordinary punctuation, including angle brackets in prose such as ``a < b``,
    is preserved: only constructs that exist to be executed are removed.

    Args:
        value: Raw input text.

    Returns:
        The text with executable fragments removed.
    """
    cleaned = value
    for pattern in _SCRIPT_PATTERNS:
        cleaned = pattern.sub("", cleaned)
    return cleaned


def sanitize_text(value: str, *, max_length: int | None = _DEFAULT_MAX_LENGTH) -> str:
    """Normalise untrusted text before it is stored or echoed back.

    Unicode is normalised to NFKC first, so two visually identical strings
    compare and store identically, and homoglyph tricks lose their disguise.

    Args:
        value: Raw input text.
        max_length: Longest result kept. ``None`` leaves the length alone.

    Returns:
        The sanitised text.
    """
    normalised = unicodedata.normalize("NFKC", value)
    cleaned = normalize_whitespace(strip_control_characters(strip_markup(normalised)))
    return truncate(cleaned, max_length) if max_length else cleaned


def sanitize_for_log(value: Any, *, max_length: int = 200) -> str:
    """Return a value safe to interpolate into a log line or header.

    Newlines and control characters are removed so a caller cannot forge a
    second log entry — or a second HTTP header — by embedding one in a field
    the service echoes.

    Args:
        value: Value to render.
        max_length: Longest result kept.

    Returns:
        Single-line, control-free text.
    """
    return truncate(_LOG_UNSAFE_RE.sub(" ", str(value)).strip(), max_length)


def sanitize_filename(value: str, *, fallback: str = "file", max_length: int = 120) -> str:
    """Return a filename safe to write inside this service's storage.

    Any directory component is discarded rather than escaped: a name arriving
    as ``../../etc/passwd`` becomes ``passwd``. A name that sanitises down to
    nothing falls back rather than producing an empty path.

    Args:
        value: Raw filename, possibly containing a path.
        fallback: Name used when nothing usable survives.
        max_length: Longest result kept.

    Returns:
        A single path segment containing only safe characters.
    """
    candidate = PurePosixPath(value.replace("\\", "/")).name
    cleaned = _UNSAFE_FILENAME_RE.sub("_", candidate).strip("._")
    return truncate(cleaned, max_length) if cleaned else fallback


def sanitize_search_term(value: str, *, max_length: int = 200) -> str:
    """Normalise a free-text search term.

    The term reaches the database as a bound parameter, so nothing needs
    escaping for safety; the wildcards are neutralised so a caller searching
    for ``100%`` finds that literal text rather than matching everything.

    Args:
        value: Raw search term.
        max_length: Longest term accepted.

    Returns:
        The normalised term, with LIKE wildcards escaped.
    """
    cleaned = sanitize_text(value, max_length=max_length)
    return cleaned.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def sanitize_mapping(
    payload: dict[str, Any], *, max_length: int | None = _DEFAULT_MAX_LENGTH
) -> dict[str, Any]:
    """Sanitise every string in a nested payload, in place of its values.

    Used for the free-form metadata a client attaches to a favourite: the
    structure is theirs, but the strings inside it are still echoed back to
    other requests and should carry nothing executable.

    Args:
        payload: Mapping to clean.
        max_length: Longest string value kept.

    Returns:
        A new mapping with the same shape and sanitised strings.
    """
    cleaned: dict[str, Any] = {}
    for key, value in payload.items():
        safe_key = sanitize_text(str(key), max_length=100)
        if isinstance(value, str):
            cleaned[safe_key] = sanitize_text(value, max_length=max_length)
        elif isinstance(value, dict):
            cleaned[safe_key] = sanitize_mapping(value, max_length=max_length)
        elif isinstance(value, list):
            cleaned[safe_key] = [
                sanitize_text(item, max_length=max_length) if isinstance(item, str) else item
                for item in value
            ]
        else:
            cleaned[safe_key] = value
    return cleaned


__all__ = [
    "sanitize_filename",
    "sanitize_for_log",
    "sanitize_mapping",
    "sanitize_search_term",
    "sanitize_text",
    "strip_markup",
]
