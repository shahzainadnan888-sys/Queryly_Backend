"""Server-sent event framing.

Encodes payloads into the ``data:``-prefixed frames the EventSource protocol
expects. Kept separate from the routes so any future streaming endpoint frames
its output identically.
"""

from __future__ import annotations

import json
from typing import Any

from app.core.constants import SSE_DONE_SENTINEL


def sse_event(payload: dict[str, Any]) -> str:
    r"""Encode a payload as one server-sent event frame.

    Newlines inside the JSON would split the frame, so the payload is written
    without indentation and with ``ensure_ascii`` off to keep multi-byte text
    compact.

    Args:
        payload: JSON-serialisable event body.

    Returns:
        A complete ``data: …\\n\\n`` frame.
    """
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    return f"data: {body}\n\n"


def sse_error(code: str, message: str) -> str:
    """Encode a terminal error frame.

    Args:
        code: Machine-readable error code.
        message: Human-readable error message.

    Returns:
        A complete frame carrying an ``error`` event.
    """
    return sse_event({"event": "error", "code": code, "message": message})


def sse_sentinel() -> str:
    """Return the frame that marks the end of a stream."""
    return f"data: {SSE_DONE_SENTINEL}\n\n"


def sse_comment(text: str) -> str:
    """Return a comment frame, which clients ignore.

    Useful as a keep-alive on idle connections.

    Args:
        text: Comment text.

    Returns:
        A complete comment frame.
    """
    return f": {text}\n\n"


__all__ = ["sse_comment", "sse_error", "sse_event", "sse_sentinel"]
