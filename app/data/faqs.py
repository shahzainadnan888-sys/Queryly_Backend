"""The answered-questions library the assistant draws on.

Kept as data rather than baked into a prompt for two reasons: the same entries
are served through ``GET /support/faqs`` for a help page, and an answer the
assistant gives should be the answer the help page shows. When these move into
a table, :func:`search_faqs` becomes a query and nothing above it changes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final


@dataclass(frozen=True, slots=True)
class FaqEntry:
    """One answered question.

    Attributes:
        id: Stable identifier, safe to deep-link to.
        category: Grouping shown in the help centre.
        question: The question as a customer would ask it.
        answer: The answer, in Markdown.
        keywords: Extra terms that should match this entry. They carry the
            vocabulary a customer uses but the question does not contain —
            "deposit" for the payments entry, "viewing" for the visit one —
            without which a keyword search misses the obvious question.
    """

    id: str
    category: str
    question: str
    answer: str
    keywords: tuple[str, ...] = field(default_factory=tuple)


FAQ_ENTRIES: Final[tuple[FaqEntry, ...]] = (
    FaqEntry(
        id="how-to-rent",
        category="Renting",
        question="How do I rent a property?",
        answer=(
            "Renting through Queryly takes four steps:\n\n"
            "1. **Shortlist** — search by city, area and budget, and save what you like.\n"
            "2. **Visit** — book a viewing from any listing. Slots run from "
            "10:00 to 18:00, seven days a week.\n"
            "3. **Apply** — tell your agent you want the property. They will ask for "
            "your CNIC and proof of income.\n"
            "4. **Sign** — the tenancy agreement is signed at the branch office and "
            "the keys are handed over once the deposit clears.\n\n"
            "Most tenancies complete within a week of the viewing."
        ),
        keywords=("rent", "rental", "tenant", "lease", "tenancy"),
    ),
    FaqEntry(
        id="how-to-buy",
        category="Buying",
        question="How do I buy a property?",
        answer=(
            "The purchase runs in five stages:\n\n"
            "1. **Shortlist and view** the properties that fit your budget.\n"
            "2. **Make an offer** through your agent. We put it to the owner in writing.\n"
            "3. **Token payment** — once the offer is accepted, a token amount holds "
            "the property and takes it off the market.\n"
            "4. **Verification** — we confirm the title with the relevant development "
            "authority and check the property is free of encumbrance.\n"
            "5. **Transfer** — the balance is paid and the transfer is registered in "
            "your name.\n\n"
            "Verification and transfer together usually take three to six weeks."
        ),
        keywords=("buy", "purchase", "buying", "sale", "own", "transfer"),
    ),
    FaqEntry(
        id="required-documents",
        category="Documents",
        question="What documents are required?",
        answer=(
            "**To rent**\n\n"
            "- CNIC (or passport for a non-resident)\n"
            "- Proof of income — three months of salary slips or bank statements\n"
            "- Two passport photographs\n"
            "- A reference, usually an employer or a previous landlord\n\n"
            "**To buy**\n\n"
            "- CNIC (or NICOP for an overseas Pakistani)\n"
            "- Proof of funds\n"
            "- Tax number (NTN) where the purchase is in a company's name\n\n"
            "Originals are seen once and returned; we keep attested copies."
        ),
        keywords=("documents", "paperwork", "cnic", "nicop", "requirements", "papers"),
    ),
    FaqEntry(
        id="office-timings",
        category="Company",
        question="What are your office timings?",
        answer=(
            "Our offices are open:\n\n"
            "| Days | Hours |\n"
            "| ---- | ----- |\n"
            "| Monday – Friday | 09:00 – 18:00 |\n"
            "| Saturday | 10:00 – 16:00 |\n"
            "| Sunday | Closed |\n\n"
            "Property viewings can be booked seven days a week between 10:00 and "
            "18:00, including Sundays. The assistant here answers at any hour."
        ),
        keywords=("timing", "timings", "hours", "open", "closed", "when"),
    ),
    FaqEntry(
        id="office-location",
        category="Company",
        question="Where is your office?",
        answer=(
            "Our head office is at **Plot 27, Blue Area, Islamabad**, opposite the "
            "Jinnah Avenue metro stop.\n\n"
            "We also have branches in Lahore (Gulberg III), Karachi (Clifton Block 2) "
            "and Peshawar (University Town). Ask for the address of any branch and I "
            "will give you directions."
        ),
        keywords=("office", "address", "location", "branch", "where", "visit"),
    ),
    FaqEntry(
        id="payment-methods",
        category="Payments",
        question="What payment methods do you accept?",
        answer=(
            "We accept:\n\n"
            "- **Bank transfer** — the usual method, and the only one for a purchase\n"
            "- **Pay order or demand draft**\n"
            "- **Cheque**, subject to clearance\n"
            "- **Card** at any branch, for booking and service fees only\n\n"
            "We do **not** accept cash for a property transaction, and we never ask "
            "you to transfer money to a personal account. Every payment goes to a "
            "company account, and you get a receipt against your reference number."
        ),
        keywords=("payment", "pay", "deposit", "transfer", "cash", "card", "cheque"),
    ),
    FaqEntry(
        id="foreigners-buying",
        category="Buying",
        question="Can foreigners buy property?",
        answer=(
            "**Overseas Pakistanis** can buy freely, on the same terms as residents, "
            "using a NICOP.\n\n"
            "**Foreign nationals** can buy residential property, but the process is "
            "different: the purchase needs a No Objection Certificate from the Board "
            "of Investment, funds must arrive through formal banking channels, and "
            "some cantonment and border areas are restricted altogether.\n\n"
            "Tell us your nationality and the city you are interested in and we will "
            "confirm exactly what applies."
        ),
        keywords=("foreigner", "foreign", "overseas", "expat", "nicop", "non-resident"),
    ),
    FaqEntry(
        id="schedule-visit",
        category="Visits",
        question="How can I schedule a visit?",
        answer=(
            "Ask me — tell me which property and when suits you, and I will book it.\n\n"
            "You can also book from the listing itself. A few things to know:\n\n"
            "- Slots run **10:00 to 18:00**, seven days a week\n"
            "- Book at least **two hours ahead**\n"
            "- You can book up to **90 days** in advance\n"
            "- An agent meets you at the property and carries the documents\n\n"
            "You will get a confirmation with the agent's number."
        ),
        keywords=("visit", "viewing", "appointment", "schedule", "book", "tour", "see"),
    ),
    FaqEntry(
        id="cancel-booking",
        category="Visits",
        question="Can I cancel a booking?",
        answer=(
            "Yes. A **viewing** can be cancelled or moved at any time, free of "
            "charge — just tell me, or use the cancel button on the booking.\n\n"
            "A **property booking** backed by a token payment is different:\n\n"
            "- Cancel within **7 days** and the token is refunded in full\n"
            "- Cancel after that and a service charge is deducted\n"
            "- Once the transfer is registered the sale is final\n\n"
            "If you want to cancel a booking, I can open a refund request for you now."
        ),
        keywords=("cancel", "cancellation", "refund", "reschedule", "change", "postpone"),
    ),
    FaqEntry(
        id="refund-process",
        category="Payments",
        question="How do refunds work?",
        answer=(
            "Raise a refund request — I can do it for you — and it moves through:\n\n"
            "**Pending** → **Approved** → **Processing** → **Completed**\n\n"
            "A request is reviewed within two working days. Once approved, the money "
            "reaches the account it came from in seven to ten working days.\n\n"
            "If a request is rejected you are told why, and you can escalate it to a "
            "human agent."
        ),
        keywords=("refund", "money back", "reimburse", "return", "cancel payment"),
    ),
    FaqEntry(
        id="agent-fees",
        category="Payments",
        question="What are your agent fees?",
        answer=(
            "- **Renting** — one month's rent, split equally between landlord and "
            "tenant, so a tenant pays half a month\n"
            "- **Buying** — 1% of the sale price from the buyer and 1% from the seller\n\n"
            "The fee is due when the agreement is signed, not before. There is no "
            "charge for searching, for a viewing, or for anything the assistant does."
        ),
        keywords=("fee", "fees", "commission", "charges", "cost", "price"),
    ),
    FaqEntry(
        id="property-verification",
        category="Buying",
        question="Do you verify the properties you list?",
        answer=(
            "Yes. Before a listing goes live we confirm the owner's identity, check "
            "the title against the development authority's record, and photograph the "
            "property ourselves.\n\n"
            "For a purchase we go further and confirm the property is free of "
            "encumbrance and that all dues are settled, before any money moves.\n\n"
            "If you believe a listing is wrong, tell me and I will raise a complaint — "
            "the listing is pulled while it is checked."
        ),
        keywords=("verify", "verification", "genuine", "fake", "scam", "authentic", "legal"),
    ),
)


def faq_categories() -> tuple[str, ...]:
    """Return every category in the library, in first-appearance order.

    Ordered by appearance rather than alphabetically so the help centre reads
    in the order the entries were curated.

    Returns:
        The category names, without duplicates.
    """
    seen: dict[str, None] = {}
    for entry in FAQ_ENTRIES:
        seen.setdefault(entry.category, None)
    return tuple(seen)


def search_faqs(
    term: str | None = None,
    *,
    category: str | None = None,
    limit: int | None = None,
) -> tuple[FaqEntry, ...]:
    """Return the entries matching a term and a category, best match first.

    Scoring is deliberately simple — a question hit beats a keyword hit, which
    beats a body hit — because the library is a dozen entries. It is the same
    ordering a database ``ts_rank`` would give at this size, without needing one.

    Args:
        term: Free-text term. A blank term returns everything in curated order.
        category: Restrict to one category, matched case-insensitively.
        limit: Largest number of entries to return.

    Returns:
        The matching entries.
    """
    entries = FAQ_ENTRIES
    if category:
        wanted = category.strip().lower()
        entries = tuple(entry for entry in entries if entry.category.lower() == wanted)

    needle = (term or "").strip().lower()
    if not needle:
        return entries[:limit] if limit else entries

    scored: list[tuple[int, int, FaqEntry]] = []
    for position, entry in enumerate(entries):
        score = 0
        if needle in entry.question.lower():
            score += 5
        if any(needle in keyword or keyword in needle for keyword in entry.keywords):
            score += 3
        if needle in entry.answer.lower():
            score += 1
        if score:
            # Position is the tie-break, so equally-scoring entries keep their
            # curated order instead of coming back in an arbitrary one.
            scored.append((-score, position, entry))

    scored.sort()
    matches = tuple(entry for _, _, entry in scored)
    return matches[:limit] if limit else matches


__all__ = ["FAQ_ENTRIES", "FaqEntry", "faq_categories", "search_faqs"]
