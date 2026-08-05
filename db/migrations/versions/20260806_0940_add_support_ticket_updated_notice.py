"""Record the notification raised when support replies to a ticket.

A second ``ALTER TYPE ... ADD VALUE``, on ``notification_type`` this time.
See ``4c1f9ab7d2e0`` for why this runs outside the migration's transaction and
why there is nothing to reverse.

Revision ID: 7b2e4d81c6fa
Revises: 4c1f9ab7d2e0
Create Date: 2026-08-06

"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "7b2e4d81c6fa"
down_revision: str | None = "4c1f9ab7d2e0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ENUM_NAME = "notification_type"
_NEW_VALUE = "support_ticket_updated"


def upgrade() -> None:
    """Add ``support_ticket_updated`` to the notification-type enum."""
    op.execute("COMMIT")
    op.execute(f"ALTER TYPE {_ENUM_NAME} ADD VALUE IF NOT EXISTS '{_NEW_VALUE}'")


def downgrade() -> None:
    """Remove the notifications using the new label, leaving the label."""
    op.execute(f"DELETE FROM notifications WHERE type = '{_NEW_VALUE}'")
