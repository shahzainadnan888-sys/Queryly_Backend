"""Bring back email verification by one-time code, and announce tickets to support.

Verification returns in the form it always had — a six-digit code, hashed,
short-lived and attempt-capped — but **not** the link half of it: the
``email_verification_tokens`` table stays dropped, because one mechanism that
works is better than two that have to agree. The email-change flow stays
dropped too; nothing in this revision reintroduces ``users.pending_email``.

``support_ticket_admin`` is new rather than restored. A raised ticket is now
mailed to the support inbox as well as to its author, and the two are separate
labels so the delivery log can answer "was support told" on its own.

**Adding an enum member cannot run inside a transaction block**, and Alembic
wraps a migration in one, so those statements come last — after the structural
DDL has committed — and are written ``IF NOT EXISTS`` so a database that
already has the label is left alone.

The downgrade removes what this added, including the log rows carrying the
three new labels, so the labels themselves can stay behind harmlessly. It
cannot un-verify nothing: accounts verified while this was live come back as
unverified, because the column recording it is what goes.

Revision ID: c3f7a91d84be
Revises: b8e41c60f7a2
Create Date: 2026-08-09

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c3f7a91d84be"
down_revision: str | None = "b8e41c60f7a2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Message kinds this revision introduces.
_NEW_EMAIL_TYPES: tuple[str, ...] = (
    "verification_otp",
    "welcome",
    "support_ticket_admin",
)


def upgrade() -> None:
    """Add the verified flag, the code table and the three message kinds."""
    op.add_column(
        "users",
        sa.Column(
            "is_verified",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )

    otp_purpose = postgresql.ENUM("email_verification", name="otp_purpose", create_type=False)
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
    # The two queries this table serves: "is there a live code for this
    # account" and "which codes can be swept".
    op.create_index(
        "ix_one_time_codes_user_purpose_consumed",
        "one_time_codes",
        ["user_id", "purpose", "consumed"],
    )
    op.create_index(
        "ix_one_time_codes_expires_consumed", "one_time_codes", ["expires_at", "consumed"]
    )

    # Last, and outside the transaction: see the module docstring.
    op.execute("COMMIT")
    for label in _NEW_EMAIL_TYPES:
        op.execute(f"ALTER TYPE email_type ADD VALUE IF NOT EXISTS '{label}'")


def downgrade() -> None:
    """Drop the code table and the verified flag, and clear the new log rows."""
    # The labels stay — Postgres has no DROP VALUE, and recreating the type to
    # lose three would rewrite the whole log table. The rows using them go, so
    # re-applying the upgrade starts clean.
    # The labels are module constants, not input; the interpolation is how a
    # literal list reaches DDL and there is no caller who could shape it.
    labels = ", ".join(f"'{label}'" for label in _NEW_EMAIL_TYPES)
    op.execute(f"DELETE FROM email_logs WHERE email_type::text IN ({labels})")  # noqa: S608

    op.drop_table("one_time_codes")
    op.execute("DROP TYPE IF EXISTS otp_purpose")
    op.drop_column("users", "is_verified")
