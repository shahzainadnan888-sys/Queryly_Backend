"""Seed data for the property catalogue.

Stands in for an agency feed. Rather than several thousand lines of literals,
the catalogue is *composed*: real neighbourhoods with real coordinates and real
landmarks are combined with per-type templates carrying plausible price bands,
sizes and descriptions.

The composition is **deterministic**. A fixed seed drives every choice, so the
same catalogue is produced on every machine and every run — which is what lets
a test assert "the cheapest three-bedroom flat in Lahore" and still mean
something tomorrow. Nothing here reads the clock or the system entropy pool.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Final

from app.common.enums import (
    FurnishingStatus,
    ListingType,
    PropertyStatus,
    PropertyType,
)

#: Seed fixing every choice the generator makes. Change it and the whole
#: catalogue changes, so it is pinned rather than derived.
_SEED: Final[int] = 20_260_805

#: Rupee amounts are round in the market — nobody lists a flat at 14,237,891 —
#: so generated prices are rounded to this many rupees.
_PRICE_ROUNDING: Final[int] = 100_000
_RENT_ROUNDING: Final[int] = 5_000


@dataclass(frozen=True, slots=True)
class Neighbourhood:
    """A named area within a city, with a representative coordinate."""

    name: str
    latitude: float
    longitude: float
    landmarks: tuple[str, ...]
    #: Multiplier applied to the city's baseline price. Blue-chip addresses
    #: cost more per square foot than the city average, and a catalogue where
    #: every area costs the same makes "near DHA" a meaningless filter.
    premium: float = 1.0


@dataclass(frozen=True, slots=True)
class City:
    """A city Queryly lists property in."""

    name: str
    #: Baseline sale price per square foot, in rupees.
    price_per_sqft: int
    #: Monthly rent per square foot, in rupees.
    rent_per_sqft: float
    neighbourhoods: tuple[Neighbourhood, ...]


@dataclass(frozen=True, slots=True)
class PropertySeed:
    """One generated listing, ready to be written to the catalogue."""

    title: str
    description: str
    city: str
    area: str
    address: str
    property_type: PropertyType
    listing_type: ListingType
    status: PropertyStatus
    price: Decimal
    bedrooms: int | None
    bathrooms: int | None
    area_sqft: int
    parking_spaces: int
    furnished: FurnishingStatus
    latitude: float
    longitude: float
    thumbnail: str
    gallery: tuple[str, ...]
    nearby_landmarks: tuple[str, ...]
    amenities: dict[str, Any] = field(default_factory=dict)
    owner_name: str | None = None
    owner_phone: str | None = None


CITIES: Final[tuple[City, ...]] = (
    City(
        name="Islamabad",
        price_per_sqft=22_000,
        rent_per_sqft=55.0,
        neighbourhoods=(
            Neighbourhood(
                "DHA Phase 2",
                33.5340,
                73.1650,
                ("Giga Mall", "DHA Golf Club", "Islamabad Expressway"),
                premium=1.30,
            ),
            Neighbourhood(
                "F-7",
                33.7180,
                73.0550,
                ("Jinnah Super Market", "Faisal Mosque", "Margalla Hills"),
                premium=1.65,
            ),
            Neighbourhood(
                "F-11",
                33.6870,
                72.9960,
                ("F-11 Markaz", "Kachnar Park", "Islamabad Metro Bus"),
                premium=1.40,
            ),
            Neighbourhood(
                "G-13",
                33.6420,
                72.9520,
                ("Kashmir Highway", "NUST University", "G-13 Markaz"),
                premium=1.00,
            ),
            Neighbourhood(
                "Bahria Town Phase 8",
                33.5210,
                73.0980,
                ("Bahria Cricket Stadium", "Grand Jamia Mosque", "Bahria Hospital"),
                premium=0.90,
            ),
        ),
    ),
    City(
        name="Rawalpindi",
        price_per_sqft=13_000,
        rent_per_sqft=32.0,
        neighbourhoods=(
            Neighbourhood(
                "Bahria Town Phase 4",
                33.5120,
                73.0890,
                ("Bahria Town Mosque", "Eiffel Tower Chowk", "Bahria Golf City"),
                premium=1.20,
            ),
            Neighbourhood(
                "Saddar",
                33.5980,
                73.0480,
                ("Rawalpindi Railway Station", "Ayub National Park", "Raja Bazaar"),
                premium=0.85,
            ),
            Neighbourhood(
                "Chaklala Scheme 3",
                33.5760,
                73.0930,
                ("Benazir Bhutto International", "Askari Mall", "CMH Rawalpindi"),
                premium=1.15,
            ),
            Neighbourhood(
                "Gulraiz Housing Scheme",
                33.5570,
                73.1120,
                ("Bahria University", "PWD Housing", "Islamabad Expressway"),
                premium=0.95,
            ),
        ),
    ),
    City(
        name="Lahore",
        price_per_sqft=18_000,
        rent_per_sqft=44.0,
        neighbourhoods=(
            Neighbourhood(
                "DHA Phase 5",
                31.4740,
                74.4020,
                ("Lahore Ring Road", "Packages Mall", "DHA Sports Complex"),
                premium=1.45,
            ),
            Neighbourhood(
                "Gulberg III",
                31.5150,
                74.3480,
                ("Liberty Market", "Main Boulevard Gulberg", "Jinnah Hospital"),
                premium=1.35,
            ),
            Neighbourhood(
                "Model Town",
                31.4830,
                74.3210,
                ("Model Town Park", "Model Town Link Road", "Kalma Chowk"),
                premium=1.20,
            ),
            Neighbourhood(
                "Johar Town",
                31.4690,
                74.2790,
                ("Emporium Mall", "Expo Centre Lahore", "Shaukat Khanum Hospital"),
                premium=1.10,
            ),
            Neighbourhood(
                "Bahria Town Sector C",
                31.3670,
                74.1830,
                ("Bahria Grand Mosque", "Talwar Chowk", "Bahria Town Hospital"),
                premium=0.85,
            ),
        ),
    ),
    City(
        name="Karachi",
        price_per_sqft=20_000,
        rent_per_sqft=48.0,
        neighbourhoods=(
            Neighbourhood(
                "DHA Phase 6",
                24.8020,
                67.0510,
                ("Dolmen Mall Clifton", "Seaview Beach", "Nueplex Cinema"),
                premium=1.50,
            ),
            Neighbourhood(
                "Clifton Block 2",
                24.8130,
                67.0300,
                ("Clifton Beach", "Park Towers", "Mohatta Palace"),
                premium=1.55,
            ),
            Neighbourhood(
                "Gulshan-e-Iqbal",
                24.9200,
                67.0970,
                ("NIPA Chowrangi", "Karachi University", "Aga Khan Hospital"),
                premium=1.00,
            ),
            Neighbourhood(
                "Bahria Town Karachi",
                25.0180,
                67.3120,
                ("Bahria Grand Mosque", "Danzoo Safari", "Super Highway"),
                premium=0.75,
            ),
            Neighbourhood(
                "North Nazimabad",
                24.9420,
                67.0380,
                ("Five Star Chowrangi", "Hyderi Market", "Ziauddin Hospital"),
                premium=0.90,
            ),
        ),
    ),
    City(
        name="Peshawar",
        price_per_sqft=11_000,
        rent_per_sqft=26.0,
        neighbourhoods=(
            Neighbourhood(
                "Hayatabad Phase 3",
                33.9930,
                71.4390,
                ("Hayatabad Medical Complex", "Bagh-e-Naran Park", "Ring Road"),
                premium=1.25,
            ),
            Neighbourhood(
                "University Town",
                34.0020,
                71.4880,
                ("University of Peshawar", "Khyber Medical College", "Jamrud Road"),
                premium=1.30,
            ),
            Neighbourhood(
                "Regi Model Town",
                34.0290,
                71.4520,
                ("Regi Lalma", "Peshawar BRT", "Warsak Road"),
                premium=0.85,
            ),
        ),
    ),
    City(
        name="Faisalabad",
        price_per_sqft=10_500,
        rent_per_sqft=24.0,
        neighbourhoods=(
            Neighbourhood(
                "Wapda City",
                31.3910,
                73.1120,
                ("Wapda City Park", "Canal Road", "Allied Hospital"),
                premium=1.10,
            ),
            Neighbourhood(
                "Madina Town",
                31.4130,
                73.1090,
                ("Susan Road", "Kohinoor City", "Faisalabad Institute of Cardiology"),
                premium=1.20,
            ),
            Neighbourhood(
                "Peoples Colony",
                31.4180,
                73.0870,
                ("D Ground", "Clock Tower", "Faisalabad Railway Station"),
                premium=1.05,
            ),
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class _Template:
    """The shape of one kind of listing.

    Attributes:
        property_type: Kind of property produced.
        titles: Headline patterns; ``{beds}``, ``{area}`` and ``{city}`` are
            substituted.
        sqft_range: Inclusive bounds on the covered area.
        bedroom_range: Inclusive bounds on bedrooms, or ``None`` where the
            concept does not apply.
        bathroom_offset: Subtracted from the bedroom count to derive bathrooms,
            floored at one.
        parking_range: Inclusive bounds on parking spaces.
        blurb: Description pattern.
        amenities: Amenity flags every listing of this kind carries.
    """

    property_type: PropertyType
    titles: tuple[str, ...]
    sqft_range: tuple[int, int]
    bedroom_range: tuple[int, int] | None
    bathroom_offset: int
    parking_range: tuple[int, int]
    blurb: str
    amenities: dict[str, bool]


_RESIDENTIAL_AMENITIES: Final[dict[str, bool]] = {
    "gas": True,
    "electricity": True,
    "water": True,
    "internet": True,
    "security": True,
}

_TEMPLATES: Final[tuple[_Template, ...]] = (
    _Template(
        property_type=PropertyType.APARTMENT,
        titles=(
            "{beds} Bedroom Apartment in {area}",
            "Modern {beds} Bed Flat, {area}",
            "Bright {beds} Bedroom Residence in {area}",
        ),
        sqft_range=(650, 2_400),
        bedroom_range=(1, 4),
        bathroom_offset=1,
        parking_range=(1, 2),
        blurb=(
            "A well-kept {beds}-bedroom apartment of {sqft} sq ft in {area}, {city}. "
            "The living area opens onto a covered balcony, the kitchen is fitted with "
            "built-in cabinetry, and the building has a standby generator, lift access "
            "and round-the-clock security. Close to {landmark}."
        ),
        amenities={**_RESIDENTIAL_AMENITIES, "lift": True, "balcony": True},
    ),
    _Template(
        property_type=PropertyType.HOUSE,
        titles=(
            "{beds} Bedroom House in {area}",
            "Family Home, {beds} Beds — {area}",
            "Well-Built {beds} Bedroom House, {area}",
        ),
        sqft_range=(1_500, 5_500),
        bedroom_range=(2, 6),
        bathroom_offset=1,
        parking_range=(1, 3),
        blurb=(
            "A {beds}-bedroom house of {sqft} sq ft on a quiet street in {area}, {city}. "
            "Double-height drawing room, separate dining, servant quarter and a lawn to "
            "the rear. Boundary wall and grille throughout. Walking distance to {landmark}."
        ),
        amenities={**_RESIDENTIAL_AMENITIES, "lawn": True, "servant_quarter": True},
    ),
    _Template(
        property_type=PropertyType.VILLA,
        titles=(
            "Luxury {beds} Bedroom Villa in {area}",
            "Detached {beds} Bed Villa — {area}",
        ),
        sqft_range=(3_000, 9_000),
        bedroom_range=(4, 7),
        bathroom_offset=0,
        parking_range=(2, 4),
        blurb=(
            "A detached {beds}-bedroom villa of {sqft} sq ft in {area}, {city}. Imported "
            "fittings, central heating and cooling, a landscaped garden and covered "
            "parking for several cars. Gated community with controlled access. "
            "Minutes from {landmark}."
        ),
        amenities={
            **_RESIDENTIAL_AMENITIES,
            "lawn": True,
            "servant_quarter": True,
            "central_ac": True,
            "swimming_pool": True,
        },
    ),
    _Template(
        property_type=PropertyType.PLOT,
        titles=(
            "Residential Plot in {area}",
            "Corner Plot — {area}, {city}",
        ),
        sqft_range=(2_250, 10_890),
        bedroom_range=None,
        bathroom_offset=0,
        parking_range=(0, 0),
        blurb=(
            "A level {sqft} sq ft residential plot in {area}, {city}. Possession is "
            "available and all development charges are paid. Utilities are laid to the "
            "boundary and the approach road is metalled. Close to {landmark}."
        ),
        amenities={"electricity": True, "gas": True, "water": True, "possession": True},
    ),
    _Template(
        property_type=PropertyType.OFFICE,
        titles=(
            "Commercial Office in {area}",
            "Fitted Office Floor — {area}",
        ),
        sqft_range=(800, 6_000),
        bedroom_range=None,
        bathroom_offset=0,
        parking_range=(2, 8),
        blurb=(
            "A {sqft} sq ft commercial office in {area}, {city}. Open-plan floor with a "
            "meeting room, pantry and separate washrooms, served by two lifts and a "
            "backup generator. Dedicated parking bays and a manned reception. "
            "Adjacent to {landmark}."
        ),
        amenities={
            "electricity": True,
            "internet": True,
            "lift": True,
            "security": True,
            "central_ac": True,
            "generator": True,
        },
    ),
    _Template(
        property_type=PropertyType.SHOP,
        titles=(
            "Retail Shop in {area}",
            "Ground Floor Shop — {area}",
        ),
        sqft_range=(200, 1_800),
        bedroom_range=None,
        bathroom_offset=0,
        parking_range=(0, 2),
        blurb=(
            "A {sqft} sq ft ground-floor retail unit in {area}, {city}, on a road with "
            "steady footfall. Roll-up shutter, glazed frontage, mezzanine storage and a "
            "separate washroom. Suits a pharmacy, café or showroom. Beside {landmark}."
        ),
        amenities={"electricity": True, "water": True, "security": True, "mezzanine": True},
    ),
)

#: How the catalogue is split across listing types. Sales dominate a Pakistani
#: portal, and a catalogue that is half rentals would misrepresent the market
#: the recommendation engine is tuned against.
_SALE_SHARE: Final[float] = 0.62

#: Availability mix. Most listings are live; a few are reserved or already gone,
#: which is what makes the status filter worth having.
_STATUS_WEIGHTS: Final[tuple[tuple[PropertyStatus, int], ...]] = (
    (PropertyStatus.AVAILABLE, 82),
    (PropertyStatus.RESERVED, 8),
    (PropertyStatus.SOLD, 6),
    (PropertyStatus.RENTED, 4),
)

_FURNISHING_WEIGHTS: Final[tuple[tuple[FurnishingStatus, int], ...]] = (
    (FurnishingStatus.UNFURNISHED, 55),
    (FurnishingStatus.SEMI_FURNISHED, 30),
    (FurnishingStatus.FURNISHED, 15),
)

_AGENTS: Final[tuple[tuple[str, str], ...]] = (
    ("Imran Sheikh", "+92 300 1234567"),
    ("Ayesha Malik", "+92 321 2345678"),
    ("Bilal Ahmed", "+92 333 3456789"),
    ("Sana Qureshi", "+92 345 4567890"),
    ("Usman Tariq", "+92 301 5678901"),
    ("Hina Farooq", "+92 322 6789012"),
)

#: Listings generated per neighbourhood. Twenty-five neighbourhoods across six
#: cities gives a catalogue in the low hundreds — enough for paging, filtering
#: and ranking to be exercised meaningfully.
_PER_NEIGHBOURHOOD: Final[int] = 6

#: Deterministic placeholder imagery. The identifier is derived from the
#: listing's position in the catalogue, so a given property always renders the
#: same picture.
_IMAGE_URL: Final[str] = "https://picsum.photos/seed/queryly-{token}/{width}/{height}"
_THUMBNAIL_SIZE: Final[tuple[int, int]] = (800, 600)
_GALLERY_SIZE: Final[tuple[int, int]] = (1280, 960)
_GALLERY_IMAGES: Final[int] = 4


def _image(token: str, size: tuple[int, int]) -> str:
    """Return a stable placeholder image URL.

    Args:
        token: Identifier making the image deterministic per listing.
        size: Width and height in pixels.

    Returns:
        The image URL.
    """
    width, height = size
    return _IMAGE_URL.format(token=token, width=width, height=height)


def _weighted[T](rng: random.Random, weights: tuple[tuple[T, int], ...]) -> T:
    """Return one option chosen according to its weight.

    Args:
        rng: Seeded generator, so the choice is reproducible.
        weights: Options paired with their relative weight.

    Returns:
        The chosen option.
    """
    population = [option for option, _ in weights]
    return rng.choices(population, weights=[weight for _, weight in weights], k=1)[0]


def _round_to(value: float, multiple: int) -> int:
    """Round ``value`` to the nearest ``multiple``, never below it."""
    return max(multiple, round(value / multiple) * multiple)


def _build(
    rng: random.Random,
    *,
    index: int,
    city: City,
    neighbourhood: Neighbourhood,
    template: _Template,
) -> PropertySeed:
    """Compose one listing from a city, an area and a template.

    Args:
        rng: Seeded generator driving every choice.
        index: Position in the catalogue, used to make imagery deterministic.
        city: City the listing sits in.
        neighbourhood: Area within the city.
        template: The kind of listing to produce.

    Returns:
        The composed listing.
    """
    sqft = rng.randint(*template.sqft_range)
    bedrooms = rng.randint(*template.bedroom_range) if template.bedroom_range else None
    bathrooms = max(1, bedrooms - template.bathroom_offset) if bedrooms is not None else None
    listing_type = ListingType.SALE if rng.random() < _SALE_SHARE else ListingType.RENT

    # Price is driven by area, the city baseline and how sought-after the
    # neighbourhood is, then jittered so the catalogue does not look computed.
    jitter = rng.uniform(0.88, 1.14)
    if listing_type is ListingType.SALE:
        raw = sqft * city.price_per_sqft * neighbourhood.premium * jitter
        price = Decimal(_round_to(raw, _PRICE_ROUNDING))
    else:
        raw = sqft * city.rent_per_sqft * neighbourhood.premium * jitter
        price = Decimal(_round_to(raw, _RENT_ROUNDING))

    landmark = rng.choice(neighbourhood.landmarks)
    title = rng.choice(template.titles).format(
        beds=bedrooms, area=neighbourhood.name, city=city.name
    )
    description = template.blurb.format(
        beds=bedrooms,
        sqft=f"{sqft:,}",
        area=neighbourhood.name,
        city=city.name,
        landmark=landmark,
    )
    agent_name, agent_phone = rng.choice(_AGENTS)
    token = f"{index:04d}"

    return PropertySeed(
        title=title,
        description=description,
        city=city.name,
        area=neighbourhood.name,
        address=f"House {rng.randint(1, 480)}, Street {rng.randint(1, 60)}, "
        f"{neighbourhood.name}, {city.name}",
        property_type=template.property_type,
        listing_type=listing_type,
        status=_weighted(rng, _STATUS_WEIGHTS),
        price=price,
        bedrooms=bedrooms,
        bathrooms=bathrooms,
        area_sqft=sqft,
        parking_spaces=rng.randint(*template.parking_range),
        furnished=(
            _weighted(rng, _FURNISHING_WEIGHTS)
            if template.property_type.is_residential
            else FurnishingStatus.UNFURNISHED
        ),
        # Offset from the area centre so listings in one neighbourhood do not
        # stack on a single pin. Roughly ±1 km.
        latitude=round(neighbourhood.latitude + rng.uniform(-0.009, 0.009), 6),
        longitude=round(neighbourhood.longitude + rng.uniform(-0.009, 0.009), 6),
        thumbnail=_image(token, _THUMBNAIL_SIZE),
        gallery=tuple(_image(f"{token}-{n}", _GALLERY_SIZE) for n in range(1, _GALLERY_IMAGES + 1)),
        nearby_landmarks=neighbourhood.landmarks,
        amenities=dict(template.amenities),
        owner_name=agent_name,
        owner_phone=agent_phone,
    )


def property_seeds() -> tuple[PropertySeed, ...]:
    """Return the full mock catalogue.

    Regenerated from the fixed seed on every call rather than cached, so a
    caller cannot mutate a shared list and change what the next caller sees.
    The catalogue is a few hundred rows, so building it is cheap and it is only
    read at seed time.

    Returns:
        Every generated listing, grouped by city and area.
    """
    rng = random.Random(_SEED)  # noqa: S311 - reproducibility, not cryptography
    seeds: list[PropertySeed] = []
    index = 0

    for city in CITIES:
        for neighbourhood in city.neighbourhoods:
            for _ in range(_PER_NEIGHBOURHOOD):
                # Cycling the templates rather than sampling them guarantees
                # every area offers a spread of property kinds; random choice
                # would leave some areas with six apartments and no houses.
                # Cycled on ``index`` alone — index already advances once per
                # listing, so adding the slot too would step through the
                # templates two at a time and skip half of them.
                template = _TEMPLATES[index % len(_TEMPLATES)]
                seeds.append(
                    _build(
                        rng,
                        index=index,
                        city=city,
                        neighbourhood=neighbourhood,
                        template=template,
                    )
                )
                index += 1

    return tuple(seeds)


__all__ = ["CITIES", "City", "Neighbourhood", "PropertySeed", "property_seeds"]
