"""Aggregate router for API version 1.

Feature routers introduced in later milestones are registered here; nothing
else in the application needs to change when a module is added.

``root.router`` is exported separately because its single route has an empty
path: FastAPI only accepts that once a non-empty version prefix is applied, so
it is mounted directly on the application in :mod:`app.main`.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.routes import (
    admin,
    auth,
    chat,
    company,
    dashboard,
    favorites,
    health,
    location,
    notifications,
    properties,
    root,
    search,
    settings,
    support,
    system,
    uploads,
    users,
    version,
    visits,
)
from app.core.dependencies import AIRateLimitDep

api_router = APIRouter()

api_router.include_router(auth.router)
api_router.include_router(users.router)

# The three modules below spend money per call — a Groq completion, a Tavily
# search, a request against free OpenStreetMap infrastructure — so each request
# is additionally counted against the caller's account, not just their address.
api_router.include_router(chat.router, dependencies=[AIRateLimitDep])
api_router.include_router(search.router, dependencies=[AIRateLimitDep])
api_router.include_router(location.router, dependencies=[AIRateLimitDep])

api_router.include_router(favorites.router)

# The real-estate module reads its own catalogue and writes its own records —
# no upstream call is made, so these are not counted against the AI allowance.
api_router.include_router(properties.router)
api_router.include_router(visits.router)
api_router.include_router(support.router)
api_router.include_router(company.router)

api_router.include_router(notifications.router)
api_router.include_router(uploads.router)
api_router.include_router(settings.router)
api_router.include_router(dashboard.router)
api_router.include_router(admin.router)
api_router.include_router(system.router)
api_router.include_router(health.router)
api_router.include_router(version.router)

root_router: APIRouter = root.router

__all__ = ["api_router", "root_router"]
