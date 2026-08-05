"""System-prompt composition.

The system prompt is assembled from independent *sections*. Each section reads
a :class:`PromptContext` and either contributes a block of text or declines by
returning ``None``, so the assembled prompt only ever mentions the capabilities
actually available on this turn.

Later milestones add a capability by writing a section and registering it —
``register_section(WebSearchSection())`` — with no change to this builder, to
:class:`~app.services.chat_service.ChatService`, or to any route. The context
already carries the fields those sections will read (``search_results``,
``places``, ``businesses``, ``location``); until something populates them the
corresponding sections simply do not exist yet and nothing is emitted.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Protocol, runtime_checkable

from app.core.config import Settings
from app.models.user import User
from app.utils.datetime_utils import utc_now

#: Identity and behaviour shared by every conversation.
BASE_SYSTEM_PROMPT: Final[str] = (
    "You are Queryly, a helpful and concise AI assistant.\n"
    "Answer accurately and get to the point. Use Markdown for structure, and "
    "fenced code blocks with a language tag for code.\n"
    "If you are unsure or lack the information to answer, say so plainly "
    "rather than guessing. Never invent sources, figures, or quotations."
)


@dataclass(slots=True)
class PromptContext:
    """Everything a section may draw on when composing the system prompt.

    The capability fields are the extension points: a later milestone fills one
    in and its section renders. They are declared here so the contract is
    stable before the features that use them exist.

    Attributes:
        user: The signed-in account, used for light personalisation.
        now: Reference time, injected so prompts are reproducible in tests.
        location: Where the user is, once a location module resolves it.
        search_results: Web-search findings to ground the answer in.
        places: Map or geocoding results.
        businesses: Business-directory results.
        extras: Anything a future section needs that has no field yet.
    """

    user: User | None = None
    now: datetime = field(default_factory=utc_now)
    location: dict[str, Any] | None = None
    search_results: list[dict[str, Any]] | None = None
    places: list[dict[str, Any]] | None = None
    businesses: list[dict[str, Any]] | None = None
    extras: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class PromptSection(Protocol):
    """One contribution to the system prompt."""

    @property
    def name(self) -> str:
        """Identifier used in logs and in the section ordering."""
        ...

    def render(self, context: PromptContext) -> str | None:
        """Return this section's text, or ``None`` to contribute nothing."""
        ...


@dataclass(frozen=True, slots=True)
class IdentitySection:
    """States who the assistant is and how it should answer."""

    name: str = "identity"

    def render(self, context: PromptContext) -> str:
        """Return the base identity block."""
        return BASE_SYSTEM_PROMPT


@dataclass(frozen=True, slots=True)
class TemporalSection:
    """Tells the model the current date, which it cannot know on its own."""

    name: str = "temporal"

    def render(self, context: PromptContext) -> str:
        """Return the current date in ISO form."""
        return f"The current date is {context.now.date().isoformat()} (UTC)."


@dataclass(frozen=True, slots=True)
class UserProfileSection:
    """Personalises answers from the profile the user filled in."""

    name: str = "user_profile"

    def render(self, context: PromptContext) -> str | None:
        """Return the known profile hints, or ``None`` when there are none."""
        user = context.user
        if user is None:
            return None

        hints: list[str] = [f"You are speaking with {user.display_name}."]
        if user.city and user.country:
            hints.append(f"They are based in {user.city}, {user.country}.")
        elif user.country:
            hints.append(f"They are based in {user.country}.")
        if user.timezone:
            hints.append(f"Their timezone is {user.timezone}.")
        if user.language and user.language != "en":
            hints.append(f"Reply in the language tagged '{user.language}' unless asked otherwise.")

        return " ".join(hints) if len(hints) > 1 or user.display_name else None


@dataclass(frozen=True, slots=True)
class WebSearchSection:
    """Grounds the answer in retrieved sources, when there are any.

    This is the section the search module fills: it renders only once
    ``PromptContext.search_results`` is populated, so an ordinary chat turn is
    unaffected by its presence.
    """

    name: str = "web_search"

    def render(self, context: PromptContext) -> str | None:
        """Return the source block, or ``None`` when nothing was retrieved."""
        results = context.search_results
        if not results:
            return None

        lines: list[str] = [
            "You have been given live web search results. Answer the question "
            "using them, and prefer them over anything you remember.",
            "Write naturally in your own words — never paste or list the raw "
            "results, and never mention that a search happened.",
            "Cite what you use inline as [1], [2] matching the numbers below.",
            "If the results do not answer the question, say so instead of guessing.",
            "End your reply with a 'Sources:' section listing only the URLs you "
            "actually used, one per line, prefixed with '• '.",
            "",
            "Search results:",
        ]
        for index, result in enumerate(results, start=1):
            published = result.get("published_at")
            dateline = f" ({published})" if published else ""
            lines.append(f"[{index}] {result.get('title', '')}{dateline}")
            lines.append(f"    URL: {result.get('url', '')}")
            if snippet := result.get("snippet"):
                lines.append(f"    {snippet}")
        return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class NearbyPlacesSection:
    """Grounds the answer in nearby places, when a search found any.

    Fills ``PromptContext.businesses`` and ``PromptContext.location``, the
    fields declared when the prompt builder was written. Like the search
    section, it renders nothing until a turn actually carries places, so an
    ordinary conversation is unaffected by its presence.
    """

    name: str = "nearby_places"

    def render(self, context: PromptContext) -> str | None:
        """Return the places block, or ``None`` when nothing was found."""
        places = context.businesses
        if not places:
            return None

        lines: list[str] = [
            "You have been given real places near the user, found on "
            "OpenStreetMap. Answer using them and nothing else.",
            "Open with one natural sentence, such as 'I found several plumbers "
            "near you.' Then list the places as a Markdown list.",
            "For each place give the name in bold, then the distance, the "
            "address, and the phone, website and opening hours when they are "
            "present. Finish each entry with its map link.",
            "Never invent a detail that is not listed below — if a place has no "
            "phone number, say nothing about its phone.",
            "Distances are straight-line, so describe them as approximate.",
        ]

        label = context.location.get("display_name") if context.location else None
        if label:
            lines.append(f"The user is near: {label}.")

        lines.append("")
        lines.append("Nearby places:")
        for index, place in enumerate(places, start=1):
            lines.append(f"[{index}] {place.get('name', '')}")
            lines.append(f"    Distance: {_metres(place.get('distance_meters'))}")
            for tag, heading in (
                ("address", "Address"),
                ("city", "City"),
                ("phone", "Phone"),
                ("website", "Website"),
            ):
                if value := place.get(tag):
                    lines.append(f"    {heading}: {value}")
            hours = place.get("opening_hours") or {}
            if raw := hours.get("raw") if isinstance(hours, dict) else None:
                lines.append(f"    Opening hours: {raw}")
            if url := place.get("osm_url"):
                lines.append(f"    Map: {url}")
        return "\n".join(lines)


def _metres(value: Any) -> str:
    """Render a distance in metres or kilometres, whichever reads better."""
    try:
        metres = float(value)
    except (TypeError, ValueError):
        return "unknown"
    return f"{metres / 1000:.1f} km" if metres >= 1000 else f"{int(metres)} m"


class SystemPromptBuilder:
    """Composes the system prompt from its registered sections.

    Sections render in registration order, so the identity block always leads
    and later capabilities append beneath it.
    """

    def __init__(self, sections: list[PromptSection] | None = None) -> None:
        """Create a builder over the given sections.

        Args:
            sections: Sections to compose. Defaults to the built-in set.
        """
        self._sections: list[PromptSection] = list(sections) if sections else default_sections()

    @property
    def sections(self) -> tuple[PromptSection, ...]:
        """The registered sections, in render order."""
        return tuple(self._sections)

    def register_section(self, section: PromptSection, *, index: int | None = None) -> None:
        """Add a section to the composition.

        Args:
            section: The section to add.
            index: Position to insert at. Appended when omitted.
        """
        if index is None:
            self._sections.append(section)
        else:
            self._sections.insert(index, section)

    def build(self, context: PromptContext | None = None) -> str:
        """Render the full system prompt.

        Args:
            context: Data the sections draw on. A default context is used when
                omitted, which yields the base prompt.

        Returns:
            The assembled prompt, with blank sections omitted.
        """
        ctx = context or PromptContext()
        blocks = [rendered for section in self._sections if (rendered := section.render(ctx))]
        return "\n\n".join(block.strip() for block in blocks)

    def as_message(self, context: PromptContext | None = None) -> dict[str, str]:
        """Render the prompt as the leading chat message.

        Args:
            context: Data the sections draw on.

        Returns:
            A ``{"role": "system", "content": ...}`` message.
        """
        return {"role": "system", "content": self.build(context)}


def default_sections() -> list[PromptSection]:
    """Return the sections every deployment starts with.

    ``WebSearchSection`` is registered unconditionally: it contributes nothing
    until a turn actually carries search results, so a plain chat turn produces
    exactly the prompt it did before the search module existed.
    """
    return [
        IdentitySection(),
        TemporalSection(),
        UserProfileSection(),
        WebSearchSection(),
        NearbyPlacesSection(),
    ]


def get_prompt_builder(config: Settings | None = None) -> SystemPromptBuilder:
    """Return a prompt builder for this deployment.

    Args:
        config: Settings instance, reserved for deployments that vary the
            section set by environment.

    Returns:
        A builder over the default sections.
    """
    del config
    return SystemPromptBuilder()


__all__ = [
    "BASE_SYSTEM_PROMPT",
    "IdentitySection",
    "NearbyPlacesSection",
    "PromptContext",
    "PromptSection",
    "SystemPromptBuilder",
    "TemporalSection",
    "UserProfileSection",
    "WebSearchSection",
    "default_sections",
    "get_prompt_builder",
]
