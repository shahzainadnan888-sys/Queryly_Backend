"""Turning a template and some context into a message.

Every message goes out as **both** HTML and plain text. A message with no text
part is a strong spam signal, and some clients — and every screen reader
working in text mode — will show the text part instead. The text alternative is
derived from the rendered HTML rather than maintained as a second template,
because two templates for one message drift apart the first time someone edits
only one of them.

Autoescaping is on. A property title, a support reply and a customer's own
enquiry all reach a template, and any of them may contain a ``<``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Final

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from app.core.config import Settings, settings
from app.data.company import company_profile

#: Where the templates live.
_TEMPLATE_DIR: Final[Path] = Path(__file__).resolve().parent.parent / "templates" / "email"

#: Blocks removed wholesale when deriving the text alternative.
_STRIP_BLOCKS: Final[re.Pattern[str]] = re.compile(
    r"<(script|style|head)\b[^>]*>.*?</\1>", re.I | re.S
)
#: Conditional comments, which carry the Outlook-only markup.
_CONDITIONALS: Final[re.Pattern[str]] = re.compile(r"<!--\[if.*?<!\[endif\]-->", re.I | re.S)
_COMMENTS: Final[re.Pattern[str]] = re.compile(r"<!--.*?-->", re.S)
_TAGS: Final[re.Pattern[str]] = re.compile(r"<[^>]+>")
_BLANK_RUNS: Final[re.Pattern[str]] = re.compile(r"\n\s*\n\s*\n+")
_SPACE_RUNS: Final[re.Pattern[str]] = re.compile(r"[ \t]{2,}")

#: Tags that should become a line break in the text alternative.
_BREAKS: Final[re.Pattern[str]] = re.compile(r"</(p|div|tr|h1|h2|h3|li|table)>|<br\s*/?>", re.I)

_ENTITIES: Final[dict[str, str]] = {
    "&nbsp;": " ",
    "&amp;": "&",
    "&lt;": "<",
    "&gt;": ">",
    "&quot;": '"',
    "&#39;": "'",
    "&copy;": "(c)",
    "&zwnj;": "",
    "&shy;": "",
    "&#847;": "",
    "&#8199;": " ",
}


@dataclass(frozen=True, slots=True)
class RenderedEmail:
    """A message ready to hand to the transport.

    Attributes:
        subject: Subject line.
        html: Rendered HTML body.
        text: Plain-text alternative, derived from the HTML.
    """

    subject: str
    html: str
    text: str


@lru_cache(maxsize=1)
def _environment() -> Environment:
    """Build the Jinja environment once per process.

    ``StrictUndefined`` is deliberate: a missing variable raises at render time
    rather than silently producing "Hi ," in somebody's inbox. A template that
    wants an optional value has to say so with ``| default``.

    Returns:
        The configured environment.
    """
    return Environment(
        loader=FileSystemLoader(_TEMPLATE_DIR),
        autoescape=select_autoescape(["html", "xml"]),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=False,
    )


class EmailRenderer:
    """Renders a template into an HTML and plain-text pair."""

    def __init__(self, config: Settings | None = None) -> None:
        """Prepare the renderer.

        Args:
            config: Settings instance. Defaults to the global singleton.
        """
        self._settings = config or settings

    def render(
        self,
        template: str,
        *,
        subject: str,
        context: dict[str, Any] | None = None,
        is_optional: bool = False,
    ) -> RenderedEmail:
        """Render one message.

        Args:
            template: File name under ``app/templates/email``, e.g.
                ``welcome.html``.
            subject: Subject line, also made available to the template.
            context: Template variables.
            is_optional: Whether this message is one a user may switch off.
                Only those carry an unsubscribe line — offering to
                unsubscribe from a password reset would be nonsense.

        Returns:
            The rendered message.

        Raises:
            jinja2.TemplateNotFound: If the template does not exist.
            jinja2.UndefinedError: If the template needs a variable the
                context did not supply.
        """
        html = (
            _environment()
            .get_template(template)
            .render(
                **self._shared(subject=subject, is_optional=is_optional),
                **(context or {}),
            )
        )
        return RenderedEmail(subject=subject, html=html, text=to_text(html))

    def _shared(self, *, subject: str, is_optional: bool) -> dict[str, Any]:
        """Return the variables every template may rely on."""
        profile = company_profile()
        return {
            "subject": subject,
            "is_optional": is_optional,
            "frontend_url": self._settings.FRONTEND_URL,
            "support_email": self._settings.SUPPORT_EMAIL,
            "company_name": profile.name,
            "company_address": profile.head_office.address,
            "social_links": [
                (network.title(), url) for network, url in profile.social_links.items()
            ],
            "year": datetime.now(UTC).year,
        }


def to_text(html: str) -> str:
    """Derive a readable plain-text alternative from rendered HTML.

    Not a general-purpose HTML-to-text converter — it only has to handle the
    markup these templates produce, which is why a regex pass is adequate here
    and would not be in the general case.

    Args:
        html: The rendered HTML body.

    Returns:
        The text alternative, with the preheader padding and Outlook-only
        markup removed.
    """
    text = _CONDITIONALS.sub("", html)
    text = _STRIP_BLOCKS.sub("", text)
    text = _COMMENTS.sub("", text)
    text = _BREAKS.sub("\n", text)
    text = _TAGS.sub("", text)

    for entity, replacement in _ENTITIES.items():
        text = text.replace(entity, replacement)

    lines = [_SPACE_RUNS.sub(" ", line).strip() for line in text.splitlines()]
    text = "\n".join(line for line in lines if line)
    return _BLANK_RUNS.sub("\n\n", text).strip()


#: Shared renderer; the Jinja environment behind it is cached anyway.
_renderer: EmailRenderer | None = None


def get_email_renderer(config: Settings | None = None) -> EmailRenderer:
    """Return the shared renderer.

    Args:
        config: Settings instance. Used only when building it the first time.

    Returns:
        The renderer.
    """
    global _renderer
    if _renderer is None:
        _renderer = EmailRenderer(config)
    return _renderer


__all__ = ["EmailRenderer", "RenderedEmail", "get_email_renderer", "to_text"]
