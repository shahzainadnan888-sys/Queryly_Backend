"""Contracts for the administration endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import EmailStr, Field

from app.common.enums import UserRole
from app.schemas.common import BaseSchema


class AdminUserDetail(BaseSchema):
    """An account as an administrator sees it, with what it owns."""

    id: UUID = Field(description="Account identifier.")
    email: EmailStr = Field(description="Registered email address.")
    username: str = Field(description="Public handle.")
    display_name: str = Field(description="Best available human-readable name.")
    is_active: bool = Field(description="Whether the account may be used.")
    is_verified: bool = Field(description="Whether the address was confirmed.")
    role: UserRole = Field(description="Authorisation role of the account.")
    is_superuser: bool = Field(
        description="Whether the account holds platform privileges. Derived from `role`."
    )
    is_deleted: bool = Field(description="Whether the account has been closed.")
    last_login: datetime | None = Field(default=None, description="Last successful sign-in, UTC.")
    created_at: datetime = Field(description="When the account was created, in UTC.")
    deleted_at: datetime | None = Field(default=None, description="When it was closed, in UTC.")
    conversations: int = Field(ge=0, description="Conversations owned.")
    messages: int = Field(ge=0, description="Messages written and received.")
    searches: int = Field(ge=0, description="Searches recorded.")
    favorites: int = Field(ge=0, description="Bookmarks held.")
    total_tokens: int = Field(ge=0, description="Model tokens billed to this account.")


class UserStatistics(BaseSchema):
    """How many accounts exist, by status."""

    total: int = Field(ge=0, description="Accounts in total, including closed ones.")
    active: int = Field(ge=0, description="Accounts that may be used.")
    inactive: int = Field(ge=0, description="Accounts suspended or closed.")
    verified: int = Field(ge=0, description="Accounts with a confirmed address.")
    deleted: int = Field(ge=0, description="Accounts that have been closed.")
    superusers: int = Field(ge=0, description="Live administrator accounts.")


class PlatformStatistics(BaseSchema):
    """The size of the platform and the load on this worker."""

    users: UserStatistics = Field(description="Account counts by status.")
    conversations: int = Field(ge=0, description="Conversations stored.")
    messages: int = Field(ge=0, description="Messages stored.")
    searches: int = Field(ge=0, description="Search-history entries stored.")
    favorites: int = Field(ge=0, description="Bookmarks stored.")
    requests: int = Field(ge=0, description="Requests this worker has handled since startup.")
    cache: dict[str, Any] = Field(
        default_factory=dict, description="Cache hit and miss counters for this worker."
    )
    uptime_seconds: float = Field(ge=0, description="Seconds since this worker started.")


class DatabaseStatistics(BaseSchema):
    """Row counts and connection-pool state for PostgreSQL."""

    healthy: bool = Field(description="Whether the database answered a probe.")
    latency_ms: float | None = Field(default=None, description="Probe latency, in milliseconds.")
    host: str = Field(default="", description="Database host, without credentials.")
    pool: dict[str, Any] = Field(default_factory=dict, description="Connection-pool counters.")
    tables: dict[str, int] = Field(default_factory=dict, description="Row count per table.")
    rows: int = Field(ge=0, description="Rows across every counted table.")


class AdminActionResult(BaseSchema):
    """The outcome of a moderation action."""

    user: AdminUserDetail = Field(description="The account after the change.")
    action: str = Field(description="What was done.")


__all__ = [
    "AdminActionResult",
    "AdminUserDetail",
    "DatabaseStatistics",
    "PlatformStatistics",
    "UserStatistics",
]
