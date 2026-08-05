"""Record asking a property's owner a question as its own kind of activity.

The third and last ``ALTER TYPE ... ADD VALUE`` of this feature. See
``4c1f9ab7d2e0`` for why it runs outside the migration's transaction and why
there is nothing to reverse.

Revision ID: 9d3a05f7be41
Revises: 7b2e4d81c6fa
Create Date: 2026-08-06

"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "9d3a05f7be41"
down_revision: str | None = "7b2e4d81c6fa"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ENUM_NAME = "activity_type"
_NEW_VALUE = "property_enquiry"


def upgrade() -> None:
    """Add ``property_enquiry`` to the activity-type enum."""
    op.execute("COMMIT")
    op.execute(f"ALTER TYPE {_ENUM_NAME} ADD VALUE IF NOT EXISTS '{_NEW_VALUE}'")


def downgrade() -> None:
    """Remove the activity entries using the new label, leaving the label."""
    op.execute(f"DELETE FROM activities WHERE activity_type = '{_NEW_VALUE}'")
