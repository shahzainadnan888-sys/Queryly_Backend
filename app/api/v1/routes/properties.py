"""The property catalogue: browsing, filtered search and recommendations."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, File, Form, Path, Query, UploadFile, status

from app.common.enums import ActivityType, EmailType, ListingType, PropertyStatus, PropertyType
from app.core.constants import (
    ALLOWED_PROPERTY_IMAGE_TYPES,
    MAX_PROPERTY_IMAGE_SIZE_BYTES,
    MAX_PROPERTY_IMAGES,
    PROPERTY_IMAGE_ALT_MAX_LENGTH,
    Tags,
)
from app.core.dependencies import (
    ActiveUserDep,
    ActivityServiceDep,
    EnquiryServiceDep,
    OptionalUserDep,
    PaginationDep,
    PropertyImageServiceDep,
    PropertyServiceDep,
    RecommendationServiceDep,
)
from app.core.exceptions import BadRequestError
from app.schemas.email import EnquirySent, PropertyEnquiryRequest
from app.schemas.platform import ClearedResponse
from app.schemas.property import (
    PropertyFacets,
    PropertyFilters,
    PropertyImageResponse,
    PropertyImageUpdate,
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
ImageIdPath = Annotated[uuid.UUID, Path(description="Property-image identifier.")]

_PROPERTY_IMAGE_TYPES = ", ".join(f"`{kind}`" for kind in sorted(ALLOWED_PROPERTY_IMAGE_TYPES))
_PROPERTY_IMAGE_MAX_MB = MAX_PROPERTY_IMAGE_SIZE_BYTES // (1024 * 1024)
_PROPERTY_IMAGE_LIMIT = MAX_PROPERTY_IMAGES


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


# ----------------------------------------------------------------------
# Photographs
# ----------------------------------------------------------------------
@router.get(
    "/{property_id}/images",
    response_model=APIResponse[list[PropertyImageResponse]],
    summary="List a property's images",
    description=(
        "Returns every photograph attached to a listing, the lead image first "
        "and the gallery after it in `sort_order`.\n\n"
        "This is the same set `GET /properties/{property_id}` returns as "
        "`thumbnail` and `gallery`, but carrying each image's identifier — "
        "which is what you need to reorder or delete one.\n\n"
        "A listing with no photographs answers `200` with an empty list, not a "
        "404. **Public**, like the rest of the catalogue."
    ),
    responses=_NOT_FOUND,
)
async def list_property_images(
    property_id: PropertyIdPath,
    images: PropertyImageServiceDep,
    _: OptionalUserDep = None,
) -> APIResponse[list[PropertyImageResponse]]:
    """Return a listing's photographs in display order."""
    stored = await images.list_images(property_id)
    return success_response(
        [PropertyImageResponse.model_validate(image) for image in stored],
        message="Property images retrieved.",
    )


@router.post(
    "/{property_id}/images",
    response_model=APIResponse[PropertyImageResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Upload a property image",
    description=(
        f"Attaches a photograph to a listing and returns it, URL included.\n\n"
        f"**Accepted:** {_PROPERTY_IMAGE_TYPES}, up to "
        f"{_PROPERTY_IMAGE_MAX_MB} MB.\n\n"
        "**The format is read from the file's bytes**, never from the "
        "`Content-Type` you send or the filename's extension — both are "
        "trivially forged. A script renamed `kitchen.jpg` is rejected with a "
        "422 whatever it claims to be. The stored path is generated "
        "server-side, so your filename never reaches the filesystem; it comes "
        "back as `original_filename` for display and is otherwise ignored.\n\n"
        "**Authorisation.** You must manage the listing — be the account in "
        "its `owner_user_id` — or hold platform privileges. A catalogue "
        "listing nobody has claimed has no owner, so only an administrator can "
        "add to it; anyone else gets a `403`.\n\n"
        "Send `is_primary=true` to make this the lead image, which demotes "
        "whichever held the slot to the gallery rather than deleting it. **The "
        "first photograph uploaded always becomes the primary**, whatever you "
        "ask for: a listing whose only picture sat in the gallery would render "
        "the no-photograph fallback while plainly having one.\n\n"
        f"A listing holds at most {_PROPERTY_IMAGE_LIMIT} photographs; the one "
        "past that answers `409`."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_409_CONFLICT,
        status.HTTP_413_CONTENT_TOO_LARGE,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def upload_property_image(
    property_id: PropertyIdPath,
    user: ActiveUserDep,
    images: PropertyImageServiceDep,
    file: Annotated[UploadFile, File(description="The photograph to store.")],
    is_primary: Annotated[bool, Form(description="Make this the listing's lead image.")] = False,
    alt_text: Annotated[
        str | None,
        Form(max_length=PROPERTY_IMAGE_ALT_MAX_LENGTH, description="What the photograph shows."),
    ] = None,
) -> APIResponse[PropertyImageResponse]:
    """Attach a photograph to a listing."""
    image = await images.add_image(
        property_id,
        file,
        actor=user,
        is_primary=is_primary,
        alt_text=alt_text,
    )
    return success_response(
        PropertyImageResponse.model_validate(image),
        message="Property image uploaded.",
    )


@router.patch(
    "/{property_id}/images/{image_id}",
    response_model=APIResponse[PropertyImageResponse],
    summary="Update a property image",
    description=(
        "Changes a photograph's role, its position in the gallery, or its "
        "description. Send only the fields you are changing.\n\n"
        "`is_primary: true` promotes it to the lead image and demotes the "
        "previous one to the gallery. **The file is relocated to match** — a "
        "promoted image moves from `gallery/` to `primary/` — so the storage "
        "layout never contradicts the database. Its `storage_key` therefore "
        "changes; read the new one off the response.\n\n"
        "Same authorisation as uploading: the listing's manager, or an "
        "administrator. An image filed under a different listing answers `404` "
        "rather than `403`, so this cannot be used to discover which "
        "identifiers are real."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_404_NOT_FOUND,
        status.HTTP_422_UNPROCESSABLE_CONTENT,
    ),
)
async def update_property_image(
    property_id: PropertyIdPath,
    image_id: ImageIdPath,
    payload: PropertyImageUpdate,
    user: ActiveUserDep,
    images: PropertyImageServiceDep,
) -> APIResponse[PropertyImageResponse]:
    """Change a photograph's role, position or description."""
    image = await images.update_image(
        property_id,
        image_id,
        actor=user,
        is_primary=payload.is_primary,
        sort_order=payload.sort_order,
        alt_text=payload.alt_text,
    )
    return success_response(
        PropertyImageResponse.model_validate(image), message="Property image updated."
    )


@router.delete(
    "/{property_id}/images/{image_id}",
    response_model=APIResponse[ClearedResponse],
    summary="Delete a property image",
    description=(
        "Removes a photograph from a listing and deletes the stored file.\n\n"
        "The row goes first and the file second: an orphaned file is a "
        "housekeeping problem, an orphaned row is a listing rendering a broken "
        "image.\n\n"
        "**Deleting the lead image promotes the next one** in the gallery — "
        "relocated as well as re-flagged — so a listing that still holds "
        "photographs does not fall back to showing none. Remove the last one "
        "and `thumbnail` becomes `null` and `gallery` empty, which is the "
        "honest answer.\n\n"
        "Same authorisation as uploading: the listing's manager, or an "
        "administrator."
    ),
    responses=error_responses(
        status.HTTP_401_UNAUTHORIZED,
        status.HTTP_403_FORBIDDEN,
        status.HTTP_404_NOT_FOUND,
    ),
)
async def delete_property_image(
    property_id: PropertyIdPath,
    image_id: ImageIdPath,
    user: ActiveUserDep,
    images: PropertyImageServiceDep,
) -> APIResponse[ClearedResponse]:
    """Remove a photograph from a listing."""
    await images.delete_image(property_id, image_id, actor=user)
    return success_response(ClearedResponse(deleted=1), message="Property image deleted.")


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
