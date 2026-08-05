"""The place taxonomy and its mapping onto OpenStreetMap tags.

OpenStreetMap describes the world with free-form key/value tags rather than a
category list, so every category Queryly exposes is defined here as one or more
tag selectors. Keeping the mapping in one table means a new category is a data
change, not a code change, and the Overpass query builder never has to know what
a "plumber" is.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final


class PlaceCategory(StrEnum):
    """A kind of place a user can search for nearby."""

    # Trades and services
    PLUMBER = "plumber"
    ELECTRICIAN = "electrician"
    MECHANIC = "mechanic"
    BARBER = "barber"
    SALON = "salon"

    # Food and drink
    RESTAURANT = "restaurant"
    CAFE = "cafe"
    COFFEE_SHOP = "coffee_shop"

    # Stays
    HOTEL = "hotel"
    AIRBNB = "airbnb"

    # Health
    HOSPITAL = "hospital"
    CLINIC = "clinic"
    PHARMACY = "pharmacy"

    # Money
    BANK = "bank"
    ATM = "atm"

    # Worship
    MOSQUE = "mosque"
    CHURCH = "church"

    # Education
    SCHOOL = "school"
    UNIVERSITY = "university"

    # Retail
    SHOPPING_MALL = "shopping_mall"
    SUPERMARKET = "supermarket"

    # Property
    PROPERTY_AGENCY = "property_agency"
    RENTAL_HOME = "rental_home"
    APARTMENT = "apartment"

    # Work and transport
    GYM = "gym"
    COWORKING_SPACE = "coworking_space"
    PETROL_STATION = "petrol_station"
    TAXI_SERVICE = "taxi_service"
    BUS_STOP = "bus_stop"
    TRAIN_STATION = "train_station"
    AIRPORT = "airport"

    # Public services
    POLICE_STATION = "police_station"
    GOVERNMENT_OFFICE = "government_office"
    POST_OFFICE = "post_office"

    @property
    def label(self) -> str:
        """Return the category as a readable phrase, e.g. ``coffee shop``."""
        return self.value.replace("_", " ")

    @property
    def selectors(self) -> tuple[OsmSelector, ...]:
        """Return the OpenStreetMap selectors this category maps to."""
        return OSM_SELECTORS[self]


@dataclass(frozen=True, slots=True)
class OsmSelector:
    """One OpenStreetMap tag filter.

    Attributes:
        key: Primary tag key, e.g. ``amenity``.
        value: Primary tag value, e.g. ``restaurant``.
        extra: Additional tags that must also match, e.g. a religion for a
            place of worship.
    """

    key: str
    value: str
    extra: tuple[tuple[str, str], ...] = ()

    def to_filter(self) -> str:
        """Render the selector as an Overpass tag filter.

        Returns:
            A filter such as ``["amenity"="place_of_worship"]["religion"="muslim"]``.
        """
        parts = [f'["{self.key}"="{self.value}"]']
        parts.extend(f'["{key}"="{value}"]' for key, value in self.extra)
        return "".join(parts)


#: Every category, expressed as the OpenStreetMap tags that describe it.
#:
#: Two categories are approximations, because OSM does not model them directly:
#: short-term rentals are mapped to the guest-house and holiday-apartment tags
#: that hosts actually use, and "homes for rent" to the estate agents that list
#: them — OSM maps buildings, not listings.
OSM_SELECTORS: Final[dict[PlaceCategory, tuple[OsmSelector, ...]]] = {
    PlaceCategory.PLUMBER: (
        OsmSelector("craft", "plumber"),
        OsmSelector("shop", "plumber"),
    ),
    PlaceCategory.ELECTRICIAN: (
        OsmSelector("craft", "electrician"),
        OsmSelector("shop", "electrical"),
    ),
    PlaceCategory.MECHANIC: (
        OsmSelector("shop", "car_repair"),
        OsmSelector("craft", "car_repair"),
    ),
    PlaceCategory.BARBER: (OsmSelector("shop", "hairdresser"),),
    PlaceCategory.SALON: (
        OsmSelector("shop", "beauty"),
        OsmSelector("shop", "massage"),
    ),
    PlaceCategory.RESTAURANT: (
        OsmSelector("amenity", "restaurant"),
        OsmSelector("amenity", "fast_food"),
    ),
    PlaceCategory.CAFE: (OsmSelector("amenity", "cafe"),),
    PlaceCategory.COFFEE_SHOP: (
        OsmSelector("amenity", "cafe", (("cuisine", "coffee_shop"),)),
        OsmSelector("shop", "coffee"),
    ),
    PlaceCategory.HOTEL: (
        OsmSelector("tourism", "hotel"),
        OsmSelector("tourism", "motel"),
        OsmSelector("tourism", "hostel"),
    ),
    PlaceCategory.AIRBNB: (
        OsmSelector("tourism", "guest_house"),
        OsmSelector("tourism", "apartment"),
        OsmSelector("tourism", "chalet"),
    ),
    PlaceCategory.HOSPITAL: (OsmSelector("amenity", "hospital"),),
    PlaceCategory.CLINIC: (
        OsmSelector("amenity", "clinic"),
        OsmSelector("amenity", "doctors"),
    ),
    PlaceCategory.PHARMACY: (OsmSelector("amenity", "pharmacy"),),
    PlaceCategory.BANK: (OsmSelector("amenity", "bank"),),
    PlaceCategory.ATM: (OsmSelector("amenity", "atm"),),
    PlaceCategory.MOSQUE: (OsmSelector("amenity", "place_of_worship", (("religion", "muslim"),)),),
    PlaceCategory.CHURCH: (
        OsmSelector("amenity", "place_of_worship", (("religion", "christian"),)),
    ),
    PlaceCategory.SCHOOL: (OsmSelector("amenity", "school"),),
    PlaceCategory.UNIVERSITY: (
        OsmSelector("amenity", "university"),
        OsmSelector("amenity", "college"),
    ),
    PlaceCategory.SHOPPING_MALL: (
        OsmSelector("shop", "mall"),
        OsmSelector("shop", "department_store"),
    ),
    PlaceCategory.SUPERMARKET: (
        OsmSelector("shop", "supermarket"),
        OsmSelector("shop", "convenience"),
    ),
    PlaceCategory.PROPERTY_AGENCY: (OsmSelector("office", "estate_agent"),),
    PlaceCategory.RENTAL_HOME: (
        OsmSelector("office", "estate_agent"),
        OsmSelector("tourism", "apartment"),
    ),
    PlaceCategory.APARTMENT: (
        OsmSelector("building", "apartments"),
        OsmSelector("tourism", "apartment"),
    ),
    PlaceCategory.GYM: (
        OsmSelector("leisure", "fitness_centre"),
        OsmSelector("leisure", "sports_centre"),
    ),
    PlaceCategory.COWORKING_SPACE: (
        OsmSelector("amenity", "coworking_space"),
        OsmSelector("office", "coworking"),
    ),
    PlaceCategory.PETROL_STATION: (OsmSelector("amenity", "fuel"),),
    PlaceCategory.TAXI_SERVICE: (OsmSelector("amenity", "taxi"),),
    PlaceCategory.BUS_STOP: (
        OsmSelector("highway", "bus_stop"),
        OsmSelector("amenity", "bus_station"),
    ),
    PlaceCategory.TRAIN_STATION: (
        OsmSelector("railway", "station"),
        OsmSelector("railway", "halt"),
    ),
    PlaceCategory.AIRPORT: (OsmSelector("aeroway", "aerodrome"),),
    PlaceCategory.POLICE_STATION: (OsmSelector("amenity", "police"),),
    PlaceCategory.GOVERNMENT_OFFICE: (
        OsmSelector("office", "government"),
        OsmSelector("amenity", "townhall"),
    ),
    PlaceCategory.POST_OFFICE: (OsmSelector("amenity", "post_office"),),
}

#: Words that name a category outright, checked before the model is consulted.
#: The longest match wins, so "coffee shop" beats "shop".
CATEGORY_KEYWORDS: Final[dict[str, PlaceCategory]] = {
    "plumber": PlaceCategory.PLUMBER,
    "plumbing": PlaceCategory.PLUMBER,
    "electrician": PlaceCategory.ELECTRICIAN,
    "mechanic": PlaceCategory.MECHANIC,
    "car repair": PlaceCategory.MECHANIC,
    "garage": PlaceCategory.MECHANIC,
    "barber": PlaceCategory.BARBER,
    "haircut": PlaceCategory.BARBER,
    "hairdresser": PlaceCategory.BARBER,
    "salon": PlaceCategory.SALON,
    "spa": PlaceCategory.SALON,
    "restaurant": PlaceCategory.RESTAURANT,
    "food": PlaceCategory.RESTAURANT,
    "eat": PlaceCategory.RESTAURANT,
    "dinner": PlaceCategory.RESTAURANT,
    "lunch": PlaceCategory.RESTAURANT,
    "coffee shop": PlaceCategory.COFFEE_SHOP,
    "coffee": PlaceCategory.COFFEE_SHOP,
    "cafe": PlaceCategory.CAFE,
    "café": PlaceCategory.CAFE,
    "hotel": PlaceCategory.HOTEL,
    "motel": PlaceCategory.HOTEL,
    "hostel": PlaceCategory.HOTEL,
    "place to stay": PlaceCategory.HOTEL,
    "airbnb": PlaceCategory.AIRBNB,
    "guest house": PlaceCategory.AIRBNB,
    "guesthouse": PlaceCategory.AIRBNB,
    "hospital": PlaceCategory.HOSPITAL,
    "emergency room": PlaceCategory.HOSPITAL,
    "clinic": PlaceCategory.CLINIC,
    "doctor": PlaceCategory.CLINIC,
    "pharmacy": PlaceCategory.PHARMACY,
    "chemist": PlaceCategory.PHARMACY,
    "drugstore": PlaceCategory.PHARMACY,
    "bank": PlaceCategory.BANK,
    "atm": PlaceCategory.ATM,
    "cash machine": PlaceCategory.ATM,
    "mosque": PlaceCategory.MOSQUE,
    "masjid": PlaceCategory.MOSQUE,
    "church": PlaceCategory.CHURCH,
    "school": PlaceCategory.SCHOOL,
    "university": PlaceCategory.UNIVERSITY,
    "college": PlaceCategory.UNIVERSITY,
    "shopping mall": PlaceCategory.SHOPPING_MALL,
    "mall": PlaceCategory.SHOPPING_MALL,
    "supermarket": PlaceCategory.SUPERMARKET,
    "grocery": PlaceCategory.SUPERMARKET,
    "gym": PlaceCategory.GYM,
    "fitness": PlaceCategory.GYM,
    "coworking": PlaceCategory.COWORKING_SPACE,
    "petrol station": PlaceCategory.PETROL_STATION,
    "petrol pump": PlaceCategory.PETROL_STATION,
    "gas station": PlaceCategory.PETROL_STATION,
    "fuel": PlaceCategory.PETROL_STATION,
    "taxi": PlaceCategory.TAXI_SERVICE,
    "cab": PlaceCategory.TAXI_SERVICE,
    "bus stop": PlaceCategory.BUS_STOP,
    "bus station": PlaceCategory.BUS_STOP,
    "train station": PlaceCategory.TRAIN_STATION,
    "railway station": PlaceCategory.TRAIN_STATION,
    "metro": PlaceCategory.TRAIN_STATION,
    "airport": PlaceCategory.AIRPORT,
    "police": PlaceCategory.POLICE_STATION,
    "government office": PlaceCategory.GOVERNMENT_OFFICE,
    "post office": PlaceCategory.POST_OFFICE,
    "estate agent": PlaceCategory.PROPERTY_AGENCY,
    "property agency": PlaceCategory.PROPERTY_AGENCY,
    "real estate": PlaceCategory.PROPERTY_AGENCY,
    "house for rent": PlaceCategory.RENTAL_HOME,
    "home for rent": PlaceCategory.RENTAL_HOME,
    "rental home": PlaceCategory.RENTAL_HOME,
    "rent a house": PlaceCategory.RENTAL_HOME,
    "apartment": PlaceCategory.APARTMENT,
    "flat for rent": PlaceCategory.APARTMENT,
}

#: Problems that imply a trade, so "my sink is leaking" reaches a plumber.
SYMPTOM_KEYWORDS: Final[dict[str, PlaceCategory]] = {
    "sink is leaking": PlaceCategory.PLUMBER,
    "leaking sink": PlaceCategory.PLUMBER,
    "leaking tap": PlaceCategory.PLUMBER,
    "leaking pipe": PlaceCategory.PLUMBER,
    "burst pipe": PlaceCategory.PLUMBER,
    "blocked drain": PlaceCategory.PLUMBER,
    "clogged drain": PlaceCategory.PLUMBER,
    "toilet is blocked": PlaceCategory.PLUMBER,
    "no hot water": PlaceCategory.PLUMBER,
    "water heater broken": PlaceCategory.PLUMBER,
    "power outage": PlaceCategory.ELECTRICIAN,
    "no electricity": PlaceCategory.ELECTRICIAN,
    "fuse blew": PlaceCategory.ELECTRICIAN,
    "wiring problem": PlaceCategory.ELECTRICIAN,
    "socket not working": PlaceCategory.ELECTRICIAN,
    "lights are flickering": PlaceCategory.ELECTRICIAN,
    "short circuit": PlaceCategory.ELECTRICIAN,
    "car broke down": PlaceCategory.MECHANIC,
    "car won't start": PlaceCategory.MECHANIC,
    "flat tyre": PlaceCategory.MECHANIC,
    "flat tire": PlaceCategory.MECHANIC,
    "engine trouble": PlaceCategory.MECHANIC,
    "i am hungry": PlaceCategory.RESTAURANT,
    "i'm hungry": PlaceCategory.RESTAURANT,
    "need medicine": PlaceCategory.PHARMACY,
    "out of cash": PlaceCategory.ATM,
    "running out of fuel": PlaceCategory.PETROL_STATION,
    "out of petrol": PlaceCategory.PETROL_STATION,
    "feeling sick": PlaceCategory.CLINIC,
    "need a haircut": PlaceCategory.BARBER,
}


def category_from_text(text: str) -> PlaceCategory | None:
    """Return the category a phrase names, or implies, if any.

    Symptoms are checked first — "my sink is leaking" should reach a plumber
    rather than matching some unrelated word — then category names, longest
    first so "coffee shop" wins over "shop".

    Args:
        text: Free-form user text.

    Returns:
        The matching category, or ``None``.
    """
    lowered = text.lower()

    for phrase, category in SYMPTOM_KEYWORDS.items():
        if phrase in lowered:
            return category

    for phrase in sorted(CATEGORY_KEYWORDS, key=len, reverse=True):
        if phrase in lowered:
            return CATEGORY_KEYWORDS[phrase]
    return None


__all__ = [
    "CATEGORY_KEYWORDS",
    "OSM_SELECTORS",
    "SYMPTOM_KEYWORDS",
    "OsmSelector",
    "PlaceCategory",
    "category_from_text",
]
