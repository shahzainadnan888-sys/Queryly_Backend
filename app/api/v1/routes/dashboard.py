"""The signed-in user's dashboard."""

from __future__ import annotations

from fastapi import APIRouter, status

from app.core.constants import Tags
from app.core.dependencies import ActiveUserDep, DashboardServiceDep
from app.schemas.dashboard import DashboardSummary
from app.schemas.response import APIResponse, ErrorResponse, ResponseSpec
from app.utils.response import success_response

router = APIRouter(prefix="/dashboard", tags=[Tags.DASHBOARD.value])

_UNAUTHORIZED: ResponseSpec = {status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}}


@router.get(
    "",
    response_model=APIResponse[DashboardSummary],
    summary="My dashboard",
    description=(
        "Everything the signed-in user's home screen needs, in one request:\n\n"
        "- **Chats** — conversations owned, archived and pinned, and how many "
        "messages they hold.\n"
        "- **Searches** — web and map searches recorded, how many were served "
        "from cache, and the split per search type.\n"
        "- **Favourites** — bookmarks held, per category.\n"
        "- **AI usage** — model tokens billed and the average per conversation.\n"
        "- **Recent activity** — the latest conversations and searches merged "
        "into one feed, newest first.\n\n"
        "Every figure is a count or a small ordered read; nothing here scans "
        "the user's whole history, so the response does not get slower the "
        "longer the account is used. The payload is cached briefly and is "
        "invalidated by the same writes that invalidate the conversation list."
    ),
    responses=_UNAUTHORIZED,
)
async def read_dashboard(
    user: ActiveUserDep, dashboard: DashboardServiceDep
) -> APIResponse[DashboardSummary]:
    """Return the caller's activity summary."""
    return success_response(await dashboard.summary(user.id), message="Dashboard retrieved.")
