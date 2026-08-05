"""The company profile the assistant answers "about us" questions from.

Stands in for a CRM record. Held as a frozen dataclass rather than a dict so a
typo in a field name fails at import rather than surfacing as a missing value
in an answer to a customer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True, slots=True)
class Branch:
    """One office."""

    name: str
    city: str
    address: str
    phone: str
    latitude: float
    longitude: float
    is_head_office: bool = False


@dataclass(frozen=True, slots=True)
class WorkingHours:
    """Opening hours for one span of days."""

    days: str
    opens: str | None
    closes: str | None

    @property
    def is_closed(self) -> bool:
        """Whether the office is shut across this span."""
        return self.opens is None or self.closes is None

    def describe(self) -> str:
        """Return the span as one human-readable line."""
        if self.is_closed:
            return f"{self.days}: Closed"
        return f"{self.days}: {self.opens} - {self.closes}"


@dataclass(frozen=True, slots=True)
class CompanyProfile:
    """Everything the assistant may say about the company itself."""

    name: str
    tagline: str
    description: str
    founded_year: int
    email: str
    phone: str
    whatsapp: str
    website: str
    services: tuple[str, ...]
    working_hours: tuple[WorkingHours, ...]
    branches: tuple[Branch, ...]
    social_links: dict[str, str]
    #: Slots within which a viewing may be booked, in 24-hour local time.
    visit_hours: tuple[str, str]

    @property
    def head_office(self) -> Branch:
        """Return the head office.

        Falls back to the first branch so the property is total even if the
        flag is ever dropped from the data.
        """
        return next(
            (branch for branch in self.branches if branch.is_head_office),
            self.branches[0],
        )

    @property
    def cities(self) -> tuple[str, ...]:
        """Return every city with an office, in listed order."""
        seen: dict[str, None] = {}
        for branch in self.branches:
            seen.setdefault(branch.city, None)
        return tuple(seen)


COMPANY_PROFILE: Final[CompanyProfile] = CompanyProfile(
    name="Queryly Estates",
    tagline="Property, answered.",
    description=(
        "Queryly Estates is a Pakistani property agency working across Islamabad, "
        "Rawalpindi, Lahore, Karachi, Peshawar and Faisalabad. We list residential "
        "and commercial property for sale and for rent, verify every listing before "
        "it goes live, and handle the paperwork from first viewing to transfer. "
        "Our AI assistant answers questions, finds property and books viewings at "
        "any hour; a human agent takes over whenever you want one."
    ),
    founded_year=2019,
    email="hello@querylyestates.pk",
    phone="+92 51 111 000 111",
    whatsapp="+92 300 1110001",
    website="https://querylyestates.pk",
    services=(
        "Residential sales",
        "Residential rentals",
        "Commercial sales and leasing",
        "Property valuation",
        "Title verification and legal support",
        "Property management",
        "Investment advisory",
        "Overseas Pakistani services",
    ),
    working_hours=(
        WorkingHours(days="Monday - Friday", opens="09:00", closes="18:00"),
        WorkingHours(days="Saturday", opens="10:00", closes="16:00"),
        WorkingHours(days="Sunday", opens=None, closes=None),
    ),
    branches=(
        Branch(
            name="Head Office",
            city="Islamabad",
            address="Plot 27, Blue Area, Jinnah Avenue, Islamabad",
            phone="+92 51 111 000 111",
            latitude=33.7078,
            longitude=73.0563,
            is_head_office=True,
        ),
        Branch(
            name="Lahore Branch",
            city="Lahore",
            address="45-C, Main Boulevard, Gulberg III, Lahore",
            phone="+92 42 111 000 112",
            latitude=31.5150,
            longitude=74.3480,
        ),
        Branch(
            name="Karachi Branch",
            city="Karachi",
            address="12, Khayaban-e-Shamsheer, Clifton Block 2, Karachi",
            phone="+92 21 111 000 113",
            latitude=24.8130,
            longitude=67.0300,
        ),
        Branch(
            name="Peshawar Branch",
            city="Peshawar",
            address="Office 8, Jamrud Road, University Town, Peshawar",
            phone="+92 91 111 000 114",
            latitude=34.0020,
            longitude=71.4880,
        ),
    ),
    social_links={
        "facebook": "https://facebook.com/querylyestates",
        "instagram": "https://instagram.com/querylyestates",
        "linkedin": "https://linkedin.com/company/querylyestates",
        "x": "https://x.com/querylyestates",
        "youtube": "https://youtube.com/@querylyestates",
    },
    visit_hours=("10:00", "18:00"),
)


def company_profile() -> CompanyProfile:
    """Return the company profile.

    Accessed through a function rather than the constant so that moving the
    profile into a table or a config service later changes only this body.

    Returns:
        The profile.
    """
    return COMPANY_PROFILE


__all__ = ["COMPANY_PROFILE", "Branch", "CompanyProfile", "WorkingHours", "company_profile"]
