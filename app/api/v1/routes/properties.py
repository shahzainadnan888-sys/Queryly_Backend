"""The property catalogue: browsing, filtered search and recommendations."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Path, Query, status

from app.common.enums import ActivityType, EmailType, ListingType, PropertyStatus, PropertyType
from app.core.constants import Tags
from app.core.dependencies import (
    ActiveUserDep,
    ActivityServiceDep,
    EnquiryServiceDep,
    OptionalUserDep,
    PaginationDep,
    PropertyServiceDep,
    RecommendationServiceDep,
)
from app.core.exceptions import BadRequestError
from app.schemas.email import EnquirySent, PropertyEnquiryRequest
from app.schemas.property import (
    PropertyFacets,
    PropertyFilters,
    PropertyRecommendation,
    PropertyResponse,
    PropertySummary,
    RecommendationRequest,
)
from app.schemas.response import APIResponse, ResponseSpec, error_responses
from app.services.email_dispatcher import Recipient
from app.services.email_dispatcher import queue as queue_email
from app.services.recommendation_service import PropertyPreferences
from app.services.support_orchestrator import extract_memory
from app.utils.response import paginated_response, success_response

router = APIRouter(prefix="/properties", tags=[Tags.PROPERTIES.value])

_NOT_FOUND: ResponseSpec = error_responses(status.HTTP_404_NOT_FOUND)
_INVALID: ResponseSpec = error_responses(status.HTTP_422_UNPROCESSABLE_CONTENT)

PropertyIdPath = Annotated[uuid.UUID, Path(description="Property identifier.")]


@router.get(
    "",
    response_model=APIResponse[list[PropertySummary]],
    summary="Browse properties",
    description=(
        "Returns the catalogue, newest first, with pagination metadata in "
        "`meta.pagination`.\n\n"
        "Every filter is optional and they combine. `area` matches as a "
        "prefix, so `DHA` finds `DHA Phase 5`. Only available listings are "
        "returned unless `status` says otherwise.\n\n"
        "`sort_by` accepts `created_at`, `price`, `area_sqft`, `bedrooms` and "
        "`city`.\n\n"
        "This endpoint is **public** — a visitor can browse before signing up."
    ),
)
async def list_properties(
    properties: PropertyServiceDep,
    pagination: PaginationDep,
    _: OptionalUserDep = None,
    q: Annotated[str | None, Query(max_length=200, description="Free-text term.")] = None,
    city: Annotated[str | None, Query(max_length=100, description="City to search.")] = None,
    area: Annotated[str | None, Query(max_length=120, description="Neighbourhood.")] = None,
    property_type: Annotated[
        list[PropertyType] | None, Query(description="Restrict to these kinds.")
    ] = None,
    listing_type: Annotated[ListingType | None, Query(description="Sale or rent listings.")] = None,
    status_filter: Annotated[
        PropertyStatus | None,
        Query(alias="status", description="Availability; omit for available only."),
    ] = PropertyStatus.AVAILABLE,
    min_price: Annotated[float | None, Query(ge=0, description="Lowest price.")] = None,
    max_price: Annotated[float | None, Query(ge=0, description="Highest price.")] = None,
    min_bedrooms: Annotated[int | None, Query(ge=0, description="Fewest bedrooms.")] = None,
    max_bedrooms: Annotated[int | None, Query(ge=0, description="Most bedrooms.")] = None,
) -> APIResponse[list[PropertySummary]]:
    """Return a page of the catalogue."""
    page = await properties.search(
        pagination,
        term=q,
        city=city,
        area=area,
        property_types=property_type,
        listing_type=listing_type,
        status=status_filter,
        min_price=Decimal(str(min_price)) if min_price is not None else None,
        max_price=Decimal(str(max_price)) if max_price is not None else None,
        min_bedrooms=min_bedrooms,
        max_bedrooms=max_bedrooms,
    )
    return paginated_response(
        [PropertySummary.model_validate(item) for item in page.items],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Properties retrieved.",
    )


@router.get(
    "/facets",
    response_model=APIResponse[PropertyFacets],
    summary="Filter options",
    description=(
        "Returns the values the catalogue can actually be filtered by — the "
        "cities and neighbourhoods holding listings, the property and listing "
        "types, and the price range.\n\n"
        "Build filter controls from this rather than from a hard-coded list, "
        "which drifts as the catalogue changes."
    ),
)
async def property_facets(
    properties: PropertyServiceDep,
    city: Annotated[str | None, Query(description="Narrow areas to one city.")] = None,
) -> APIResponse[PropertyFacets]:
    """Return the catalogue's filter options."""
    facets = await properties.facets(city=city)
    return success_response(
        PropertyFacets.model_validate(facets), message="Filter options retrieved."
    )


@router.post(
    "/search",
    response_model=APIResponse[list[PropertySummary]],
    summary="Search properties",
    description=(
        "The same search as `GET /properties`, taking the criteria in a body "
        "instead of the query string. Use this when the filter set is large "
        "enough to be awkward as query parameters — several property types "
        "plus price and room ranges.\n\n"
        "Contradictory ranges are rejected with a 422 rather than silently "
        "returning nothing: `min_price` above `max_price` is a bug in the "
        "caller, not an empty result."
    ),
    responses=_INVALID,
)
async def search_properties(
    filters: PropertyFilters,
    properties: PropertyServiceDep,
    pagination: PaginationDep,
    _: OptionalUserDep = None,
) -> APIResponse[list[PropertySummary]]:
    """Return a page of listings matching the posted criteria."""
    page = await properties.search(
        pagination,
        term=filters.query,
        city=filters.city,
        area=filters.area,
        property_types=filters.property_types,
        listing_type=filters.listing_type,
        status=filters.status,
        min_price=filters.min_price,
        max_price=filters.max_price,
        min_bedrooms=filters.min_bedrooms,
        max_bedrooms=filters.max_bedrooms,
        min_bathrooms=filters.min_bathrooms,
        min_area_sqft=filters.min_area_sqft,
        max_area_sqft=filters.max_area_sqft,
    )
    return paginated_response(
        [PropertySummary.model_validate(item) for item in page.items],
        page=page.pagination.page,
        page_size=page.pagination.page_size,
        total_items=page.pagination.total_items,
        message="Properties retrieved.",
    )


@router.post(
    "/recommend",
    response_model=APIResponse[list[PropertyRecommendation]],
    summary="Recommend properties",
    description=(
        "Ranks the catalogue against what a customer wants and returns the "
        "best matches with the reasons behind each.\n\n"
        "Preferences may be given **structurally** (`city`, `budget`, "
        '`bedrooms`) or as free text in `message` — *"I need a 3 bed flat in '
        'Lahore, budget around 2.5 crore"* — which is read for a city, a '
        "budget in local units (lac, crore, k, million), a room count and a "
        "property type. Both may be combined; explicit fields win.\n\n"
        "Constraints are **scored, not filtered**. A listing slightly over "
        "budget still appears, ranked lower, because a customer quoting a "
        "round number means approximately. Each result carries `score` from 0 "
        "to 1 and `reasons` explaining the placing."
    ),
    responses=_INVALID,
)
async def recommend_properties(
    payload: RecommendationRequest,
    recommendations: RecommendationServiceDep,
    _: OptionalUserDep = None,
) -> APIResponse[list[PropertyRecommendation]]:
    """Return ranked recommendations for the stated preferences."""
    # Free text is read first so an explicit field can override whatever the
    # message implied — a caller who sends both means the field.
    memory = extract_memory(payload.message) if payload.message else None
    preferences = PropertyPreferences(
        city=payload.city or (memory.city if memory else None),
        areas=tuple(payload.areas or (memory.areas if memory else [])),
        budget=payload.budget or (memory.budget if memory else None),
        listing_type=payload.listing_type or (memory.listing_type if memory else None),
        property_types=tuple(payload.property_types or (memory.property_types if memory else [])),
        bedrooms=(
            payload.bedrooms
            if payload.bedrooms is not None
            else (memory.bedrooms if memory else None)
        ),
        bathrooms=(
            payload.bathrooms
            if payload.bathrooms is not None
            else (memory.bathrooms if memory else None)
        ),
        keywords=tuple(memory.keywords if memory else ()),
    )

    matches = await recommendations.recommend(preferences, limit=payload.limit)
    return success_response(
        [
            PropertyRecommendation(
                property=PropertySummary.model_validate(item.listing),
                score=item.score,
                reasons=list(item.reasons),
            )
            for item in matches
        ],
        message=(
            "Recommendations generated."
            if matches
            else "Nothing in the catalogue matches those preferences."
        ),
    )


@router.get(
    "/{property_id}",
    response_model=APIResponse[PropertyResponse],
    summary="Get a property",
    description=(
        "Returns one listing in full: description, address, coordinates, the "
        "image gallery, amenity flags, nearby landmarks and the listing "
        "agent's contact details.\n\n"
        "`amenities` is an open map of flags — `gas`, `electricity`, "
        "`internet`, `lift`, `security`, `lawn`, `parking` and others "
        "depending on the property kind."
    ),
    responses=_NOT_FOUND,
)
async def get_property(
    property_id: PropertyIdPath,
    properties: PropertyServiceDep,
    _: OptionalUserDep = None,
) -> APIResponse[PropertyResponse]:
    """Return one listing in full."""
    listing = await properties.get(property_id)
    return success_response(PropertyResponse.model_validate(listing), message="Property retrieved.")


@router.post(
    "/{property_id}/contact",
    response_model=APIResponse[EnquirySent],
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ask about a property",
    description=(
        "Passes a question about a listing to whoever is selling it.\n\n"
        "**Neither side learns the other's address.** The message is sent by "
        "Queryly with a reply-to of the contact the enquirer supplied, so the "
        "owner can answer without the enquirer's address being published to "
        "them by us, and the owner's own address is never returned to the "
        "enquirer. `reply_to` echoes back where the reply has been directed so "
        "a client can show it.\n\n"
        "`contact_email` defaults to the signed-in account's address. Supply "
        "one to be replied to elsewhere.\n\n"
        "Answers `202`, not `201`: nothing is created, and the message is "
        "handed to a background task, so a response means the enquiry was "
        "accepted rather than that it has landed. A listing with no contact on "
        "file answers `400` and suggests raising a support ticket."
    ),
    responses=error_responses(
        status.HTTP_400_BAD_REQUEST,
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_404_NOT_FOUND,
    ),
)
async def contact_property_owner(
    property_id: PropertyIdPath,
    payload: PropertyEnquiryRequest,
    user: ActiveUserDep,
    enquiries: EnquiryServiceDep,
    activity: ActivityServiceDep,
    background: BackgroundTasks,
) -> APIResponse[EnquirySent]:
    """Pass an enquiry about a listing to its owner."""
    listing, destination = await enquiries.prepare(property_id)

    reply_to = payload.contact_email or user.email
    if not reply_to:
        raise BadRequestError("Supply a contact_email so the owner can reply.")

    queue_email(
        background,
        EmailType.CONTACT_OWNER,
        Recipient(email=destination, name=listing.owner_name),
        sender_name=payload.name or user.full_name or user.username,
        sender_contact=reply_to,
        property_id=listing.id,
        property_title=listing.title,
        property_address=f"{listing.area}, {listing.city}",
        message=payload.message,
    )
    background.add_task(
        activity.record,
        user_id=user.id,
        activity_type=ActivityType.PROPERTY_ENQUIRY,
        title=f"Enquired about {listing.title}",
        description=f"{listing.area}, {listing.city}",
        metadata={"property_id": str(listing.id)},
    )

    return success_response(
        EnquirySent(
            property_id=listing.id,
            reply_to=reply_to,
            detail="Your enquiry is on its way. Replies will go to the address shown.",
        ),
        message="Enquiry sent.",
    )


__all__ = ["router"]
