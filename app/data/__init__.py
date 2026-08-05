"""Static domain data backing the real-estate module.

Everything here stands in for a system Queryly does not own yet: a property
feed from an agency, a CMS holding the answered-questions library, a CRM
holding the company profile. Each is exposed through a narrow function so that
swapping the source later is a change to this package and nothing else — no
caller reads a module-level list directly.
"""

from __future__ import annotations

from app.data.company import COMPANY_PROFILE, company_profile
from app.data.faqs import FAQ_ENTRIES, FaqEntry, faq_categories, search_faqs
from app.data.properties import PropertySeed, property_seeds

__all__ = [
    "COMPANY_PROFILE",
    "FAQ_ENTRIES",
    "FaqEntry",
    "PropertySeed",
    "company_profile",
    "faq_categories",
    "property_seeds",
    "search_faqs",
]
