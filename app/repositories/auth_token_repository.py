"""Data access for the durable credential tables.

Every lookup here goes through a digest. A caller presents a raw token, the
repository hashes it and probes the unique index — the plaintext is never
compared against a stored column because no stored column holds it.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import Select, select, update

from app.core.security import hash_value
from app.models.auth_token import (
    EmailVerificationToken,
    PasswordResetToken,
    RefreshToken,
)
from app.repositories.base import BaseRepository
from app.utils.datetime_utils import utc_now


class _IssuedTokenRepository[ModelT: (RefreshToken, PasswordResetToken, EmailVerificationToken)](
    BaseRepository[ModelT]
):
    """Behaviour shared by every credential table.

    Subclasses bind the model and name the column that marks a credential
    spent, so the "is this still usable" query is written once rather than
    three times with three chances to forget the expiry check.
    """

    #: Name of the boolean column that marks the credential as spent.
    spent_column: ClassVar[str]

    async def get_by_token(self, raw_token: str) -> ModelT | None:
        """Return the row matching a raw credential, or ``None``.

        Args:
            raw_token: The credential as presented by the caller.

        Returns:
            The matching row, whatever its state — an expired or spent token
            still resolves, so the caller can tell "wrong token" from "token
            you have already used".
        """
        digest = hash_value(raw_token)
        result = await self.session.execute(self._select().where(self.model.token_hash == digest))
        return result.scalar_one_or_none()

    async def get_usable(self, raw_token: str) -> ModelT | None:
        """Return the row matching a raw credential only while it is usable.

        Args:
            raw_token: The credential as presented by the caller.

        Returns:
            The row when it is neither spent nor expired, otherwise ``None``.
        """
        row = await self.get_by_token(raw_token)
        return row if row is not None and row.is_usable else None

    async def issue(
        self,
        *,
        user_id: uuid.UUID,
        raw_token: str,
        expires_at: datetime,
        **extra: Any,
    ) -> ModelT:
        """Record a freshly minted credential.

        Args:
            user_id: Account the credential belongs to.
            raw_token: The credential; only its digest is stored.
            expires_at: When it stops being accepted, in UTC.
            **extra: Model-specific columns.

        Returns:
            The persisted row.
        """
        return await self.create(
            user_id=user_id,
            token_hash=hash_value(raw_token),
            expires_at=expires_at,
            **extra,
        )

    async def delete_expired(self, *, before: datetime | None = None) -> int:
        """Remove credentials that can no longer be used.

        Args:
            before: Cutoff; defaults to now. Rows expiring after it are kept.

        Returns:
            The number of rows removed.
        """
        cutoff = before or utc_now()
        statement = self.model.__table__.delete().where(self.model.expires_at <= cutoff)
        result = await self.session.execute(statement.execution_options(synchronize_session=False))
        return int(getattr(result, "rowcount", 0) or 0)

    def _live_for_user(self, user_id: uuid.UUID) -> Select[tuple[ModelT]]:
        """Return a statement selecting a user's unspent, unexpired rows."""
        spent = getattr(self.model, self.spent_column)
        return self._select().where(
            self.model.user_id == user_id,
            spent.is_(False),
            self.model.expires_at > utc_now(),
        )


class RefreshTokenRepository(_IssuedTokenRepository[RefreshToken]):
    """Queries over the refresh tokens issued to an account."""

    model = RefreshToken
    spent_column: ClassVar[str] = "revoked"
    sortable_fields: ClassVar[set[str] | None] = {"created_at", "expires_at"}
    filterable_fields: ClassVar[set[str] | None] = {"user_id", "revoked", "expires_at"}

    async def list_active(self, user_id: uuid.UUID) -> Sequence[RefreshToken]:
        """Return the live sessions of an account, newest first.

        Args:
            user_id: Account to inspect.

        Returns:
            The unrevoked, unexpired tokens.
        """
        result = await self.session.execute(
            self._live_for_user(user_id).order_by(RefreshToken.created_at.desc())
        )
        return result.scalars().all()

    async def revoke_all_for_user(self, user_id: uuid.UUID) -> int:
        """Revoke every live token an account holds.

        Used after a password change and on account closure: whatever else the
        holder of a stolen credential has, they lose it here.

        Args:
            user_id: Account whose sessions end.

        Returns:
            The number of tokens revoked.
        """
        statement = (
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked.is_(False))
            .values(revoked=True, revoked_at=utc_now())
        )
        result = await self.session.execute(statement.execution_options(synchronize_session=False))
        return int(getattr(result, "rowcount", 0) or 0)

    async def count_active(self, user_id: uuid.UUID) -> int:
        """Return how many live sessions an account has."""
        counted = self._live_for_user(user_id).with_only_columns(RefreshToken.id)
        result = await self.session.execute(counted)
        return len(result.all())


class PasswordResetRepository(_IssuedTokenRepository[PasswordResetToken]):
    """Queries over outstanding password-reset links."""

    model = PasswordResetToken
    spent_column: ClassVar[str] = "used"
    filterable_fields: ClassVar[set[str] | None] = {"user_id", "used", "expires_at"}

    async def invalidate_outstanding(self, user_id: uuid.UUID) -> int:
        """Spend every unused reset link an account holds.

        Called as a new link is issued and again once one is redeemed, so a
        mailbox holding several links never has more than the newest one work.

        Args:
            user_id: Account whose links are cancelled.

        Returns:
            The number of links invalidated.
        """
        statement = (
            update(PasswordResetToken)
            .where(PasswordResetToken.user_id == user_id, PasswordResetToken.used.is_(False))
            .values(used=True, used_at=utc_now())
        )
        result = await self.session.execute(statement.execution_options(synchronize_session=False))
        return int(getattr(result, "rowcount", 0) or 0)


class VerificationRepository(_IssuedTokenRepository[EmailVerificationToken]):
    """Queries over outstanding email-verification links."""

    model = EmailVerificationToken
    spent_column: ClassVar[str] = "verified"
    filterable_fields: ClassVar[set[str] | None] = {"user_id", "verified", "email", "expires_at"}

    async def latest_for_user(self, user_id: uuid.UUID) -> EmailVerificationToken | None:
        """Return the most recently issued link for an account, if any.

        Args:
            user_id: Account to inspect.

        Returns:
            The newest token, spent or not.
        """
        result = await self.session.execute(
            select(EmailVerificationToken)
            .where(EmailVerificationToken.user_id == user_id)
            .order_by(EmailVerificationToken.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def invalidate_outstanding(self, user_id: uuid.UUID) -> int:
        """Spend every unused verification link an account holds.

        Args:
            user_id: Account whose links are cancelled.

        Returns:
            The number of links invalidated.
        """
        statement = (
            update(EmailVerificationToken)
            .where(
                EmailVerificationToken.user_id == user_id,
                EmailVerificationToken.verified.is_(False),
            )
            .values(verified=True, verified_at=utc_now())
        )
        result = await self.session.execute(statement.execution_options(synchronize_session=False))
        return int(getattr(result, "rowcount", 0) or 0)


__all__ = [
    "PasswordResetRepository",
    "RefreshTokenRepository",
    "VerificationRepository",
]
