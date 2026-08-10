"""Remove the email-verification and one-time-code system.

Verification was dropped from the product: an account is usable the moment it
is registered, so nothing issues a code, spends a link, or sets a verified
flag any more. What is left behind would be columns nothing writes and tables
nothing reads.

**User accounts are untouched.** Only the two verification columns are dropped
from ``users``; every row, credential and profile field stays exactly as it is.

**Postgres cannot drop an enum value**, so ``email_type`` is rebuilt: a new type
is created with the surviving labels, the column is cast across, and the old
type is dropped. That is only safe once no row uses a departing label, which is
why the delivery-log rows for the removed messages are deleted first. Those rows
record that a verification or welcome message was once sent — they describe a
feature that no longer exists, and they are the only rows that cannot be carried
across.

The downgrade rebuilds the tables, the columns and the enum labels, but **it
cannot bring the deleted log rows back**. It says so rather than pretending to
have reversed itself. Accounts that were verified before this ran come back as
unverified, because the flag that recorded it is gone.

Revision ID: b8e41c60f7a2
Revises: 9d3a05f7be41
Create Date: 2026-08-06

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b8e41c60f7a2"
down_revision: str | None = "9d3a05f7be41"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Message kinds that no longer exist.
_REMOVED_EMAIL_TYPES: tuple[str, ...] = (
    "verification_otp",
    "welcome",
    "email_change",
    "email_changed_notice",
)

#: Every label ``email_type`` carried before this migration, in the order the
#: database reports — ``email_changed_notice`` was appended by a later
#: migration rather than slotted in beside its siblings.
_ORIGINAL_EMAIL_TYPES: tuple[str, ...] = (
    "verification_otp",
    "welcome",
    "password_reset",
    "email_change",
    "login_alert",
    "booking_confirmation",
    "booking_cancelled",
    "booking_status",
    "contact_owner",
    "support_ticket",
    "support_reply",
    "weekly_recommendations",
    "come_back",
    "miss_you",
    "email_changed_notice",
)

#: What ``email_type`` holds once the four above are gone.
_SURVIVING_EMAIL_TYPES: tuple[str, ...] = (
    "password_reset",
    "login_alert",
    "booking_confirmation",
    "booking_cancelled",
    "booking_status",
    "contact_owner",
    "support_ticket",
    "support_reply",
    "weekly_recommendations",
    "come_back",
    "miss_you",
)


def _rebuild_email_type(labels: tuple[str, ...]) -> None:
    """Recreate the ``email_type`` enum with exactly ``labels``.

    Args:
        labels: The members the rebuilt type should have, in order.
    """
    joined = ", ".join(f"'{label}'" for label in labels)
    op.execute(f"CREATE TYPE email_type_new AS ENUM ({joined})")
    op.execute(
        "ALTER TABLE email_logs ALTER COLUMN email_type TYPE email_type_new "
        "USING email_type::text::email_type_new"
    )
    op.execute("DROP TYPE email_type")
    op.execute("ALTER TYPE email_type_new RENAME TO email_type")


def upgrade() -> None:
    """Drop the verification tables, columns and enum labels."""
    # The log rows for departing labels have to go before the type is rebuilt:
    # the cast would fail on any row still holding one.
    # The labels are module constants, not input — the interpolation is how a
    # literal list reaches DDL, and there is no caller who could shape it.
    removed = ", ".join(f"'{label}'" for label in _REMOVED_EMAIL_TYPES)
    op.execute(f"DELETE FROM email_logs WHERE email_type::text IN ({removed})")  # noqa: S608
    _rebuild_email_type(_SURVIVING_EMAIL_TYPES)

    op.drop_table("one_time_codes")
    op.execute("DROP TYPE IF EXISTS otp_purpose")

    op.drop_table("email_verification_tokens")

    op.drop_column("users", "is_verified")
    op.drop_column("users", "pending_email")


def downgrade() -> None:
    """Recreate the structures, but not the delivery-log rows that were deleted."""
    op.add_column(
        "users",
        sa.Column(
            "pending_email",
            sa.String(length=320),
            nullable=True,
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "is_verified",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )

    op.create_table(
        "email_verification_tokens",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
    )
    op.create_index(
        "ix_email_verification_tokens_user_verified",
        "email_verification_tokens",
        ["user_id", "verified"],
    )
    op.create_index(
        "ix_email_verification_tokens_token_hash", "email_verification_tokens", ["token_hash"]
    )
    op.create_index(
        "ix_email_verification_tokens_user_id", "email_verification_tokens", ["user_id"]
    )
    op.create_index(
        "ix_email_verification_tokens_expires_at", "email_verification_tokens", ["expires_at"]
    )

    otp_purpose = postgresql.ENUM(
        "email_verification", "email_change", name="otp_purpose", create_type=False
    )
    otp_purpose.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "one_time_codes",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("purpose", otp_purpose, nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_one_time_codes_user_id", "one_time_codes", ["user_id"])
    op.create_index("ix_one_time_codes_purpose", "one_time_codes", ["purpose"])
    op.create_index("ix_one_time_codes_code_hash", "one_time_codes", ["code_hash"])
    op.create_index("ix_one_time_codes_expires_at", "one_time_codes", ["expires_at"])
    op.create_index(
        "ix_one_time_codes_user_purpose_consumed",
        "one_time_codes",
        ["user_id", "purpose", "consumed"],
    )
    op.create_index(
        "ix_one_time_codes_expires_consumed", "one_time_codes", ["expires_at", "consumed"]
    )

    # The labels come back so the column can hold them again. The rows that
    # used them were deleted by the upgrade and are not recoverable from here.
    _rebuild_email_type(_ORIGINAL_EMAIL_TYPES)
