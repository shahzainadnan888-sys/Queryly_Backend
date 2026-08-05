"""The company profile: offices, hours, services and contact details."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from app.core.constants import Tags
from app.core.dependencies import CompanyServiceDep
from app.schemas.response import APIResponse
from app.schemas.support import BranchResponse, CompanyResponse, WorkingHoursResponse
from app.utils.response import success_response

router = APIRouter(prefix="/company", tags=[Tags.COMPANY.value])


@router.get(
    "",
    response_model=APIResponse[CompanyResponse],
    summary="Company profile",
    description=(
        "Returns the agency's profile: what it does, the services it offers, "
        "office hours, every branch with its coordinates, contact details and "
        "social links.\n\n"
        "`visit_hours` is the window viewings can be booked in — a two-item "
        "list of `HH:MM` strings — and matches the rule the visit endpoints "
        "enforce.\n\n"
        "This endpoint is **public**: a footer or contact page needs it before "
        "anyone has signed in."
    ),
)
async def get_company(company: CompanyServiceDep) -> APIResponse[CompanyResponse]:
    """Return the company profile."""
    profile = company.profile()
    return success_response(
        CompanyResponse(
            name=profile.name,
            tagline=profile.tagline,
            description=profile.description,
            founded_year=profile.founded_year,
            email=profile.email,
            phone=profile.phone,
            whatsapp=profile.whatsapp,
            website=profile.website,
            services=list(profile.services),
            working_hours=[
                WorkingHoursResponse(
                    days=span.days,
                    opens=span.opens,
                    closes=span.closes,
                    is_closed=span.is_closed,
                )
                for span in profile.working_hours
            ],
            branches=[
                BranchResponse.model_validate(branch, from_attributes=True)
                for branch in profile.branches
            ],
            social_links=dict(profile.social_links),
            visit_hours=list(profile.visit_hours),
        ),
        message="Company profile retrieved.",
    )


@router.get(
    "/branches",
    response_model=APIResponse[list[BranchResponse]],
    summary="List offices",
    description=(
        "Returns the agency's offices, each with its address, phone number and "
        "coordinates so it can be pinned on a map.\n\n"
        "Pass `city` to narrow to one city."
    ),
)
async def list_branches(
    company: CompanyServiceDep,
    city: Annotated[str | None, Query(description="Restrict to one city.")] = None,
) -> APIResponse[list[BranchResponse]]:
    """Return the agency's offices."""
    branches = company.branches(city=city)
    return success_response(
        [BranchResponse.model_validate(branch, from_attributes=True) for branch in branches],
        message="Offices retrieved.",
    )


__all__ = ["router"]
