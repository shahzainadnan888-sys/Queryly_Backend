"""The answered-questions library and the company profile.

Both wrap :mod:`app.data`. They exist as services rather than being read
directly so that the day either moves into a table, only these bodies change —
and so the assistant and the help endpoints answer from one place.
"""

from __future__ import annotations

from app.core.config import Settings
from app.core.exceptions import NotFoundError
from app.data.company import Branch, CompanyProfile, company_profile
from app.data.faqs import FaqEntry, faq_categories, search_faqs
from app.services.base import BaseService

#: Entries handed to the model as context. Small enough to leave room for the
#: conversation, large enough that the right answer is almost always among them.
_FAQ_CONTEXT_LIMIT = 3


class FaqService(BaseService):
    """Reads over the answered-questions library."""

    def __init__(self, *, config: Settings | None = None) -> None:
        """Initialise the service.

        Args:
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(config=config)

    def list_entries(
        self,
        *,
        term: str | None = None,
        category: str | None = None,
        limit: int | None = None,
    ) -> tuple[FaqEntry, ...]:
        """Return the entries matching a term and a category.

        Args:
            term: Free-text term; blank returns the curated order.
            category: Restrict to one category.
            limit: Largest number of entries to return.

        Returns:
            The matching entries, best match first.
        """
        return search_faqs(term, category=category, limit=limit)

    def get(self, entry_id: str) -> FaqEntry:
        """Return one entry by identifier.

        Args:
            entry_id: Stable identifier of the entry.

        Returns:
            The entry.

        Raises:
            NotFoundError: If no entry carries that identifier.
        """
        for entry in search_faqs():
            if entry.id == entry_id:
                return entry
        raise NotFoundError(f"No answered question with the identifier '{entry_id}'.")

    def categories(self) -> tuple[str, ...]:
        """Return every category in the library."""
        return faq_categories()

    def context_for(self, question: str) -> tuple[FaqEntry, ...]:
        """Return the entries most likely to answer a question.

        Used by the orchestrator to put the house answer in front of the model,
        so the assistant quotes policy rather than inventing it.

        Args:
            question: What the customer asked.

        Returns:
            The best-matching entries, at most a handful.
        """
        return search_faqs(question, limit=_FAQ_CONTEXT_LIMIT)


class CompanyService(BaseService):
    """Reads over the company profile."""

    def __init__(self, *, config: Settings | None = None) -> None:
        """Initialise the service.

        Args:
            config: Settings instance. Defaults to the global singleton.
        """
        super().__init__(config=config)

    def profile(self) -> CompanyProfile:
        """Return the company profile."""
        return company_profile()

    def branches(self, *, city: str | None = None) -> tuple[Branch, ...]:
        """Return the offices, optionally narrowed to one city.

        Args:
            city: City to filter on, matched case-insensitively.

        Returns:
            The matching branches.
        """
        offices = self.profile().branches
        if not city:
            return offices
        wanted = city.strip().lower()
        return tuple(branch for branch in offices if branch.city.lower() == wanted)

    def summary(self) -> str:
        """Return the profile as a compact block for an AI prompt.

        Rendered as text rather than JSON because the model reads it as
        background, and prose costs fewer tokens than a nested object carrying
        the same facts.

        Returns:
            The company profile as Markdown.
        """
        profile = self.profile()
        hours = "; ".join(span.describe() for span in profile.working_hours)
        offices = "; ".join(f"{branch.city} — {branch.address}" for branch in profile.branches)
        return (
            f"Company: {profile.name} ({profile.tagline}), founded {profile.founded_year}.\n"
            f"About: {profile.description}\n"
            f"Services: {', '.join(profile.services)}.\n"
            f"Office hours: {hours}.\n"
            f"Viewing hours: {profile.visit_hours[0]} to {profile.visit_hours[1]}, daily.\n"
            f"Offices: {offices}.\n"
            f"Contact: {profile.phone}, {profile.email}, WhatsApp {profile.whatsapp}."
        )


__all__ = ["CompanyService", "FaqService"]
