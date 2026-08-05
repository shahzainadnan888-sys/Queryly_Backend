"""Record the notice sent when an account's email address changes.

Adding a member to a Postgres enum is ``ALTER TYPE ... ADD VALUE``, and it is
one of the few DDL statements that **cannot run inside a transaction block** on
older servers. Alembic wraps a migration in one, so the connection is committed
first and the statement issued outside it.

There is no downgrade for this. Postgres has no ``DROP VALUE``: removing a
member means recreating the type, rewriting every column that uses it and
re-establishing the defaults and constraints hanging off it — all to remove a
label that costs nothing to leave in place. The downgrade deletes the rows that
use the new label instead, so re-applying the upgrade is clean, and says so
rather than pretending to have reversed itself.

Revision ID: 4c1f9ab7d2e0
Revises: 323733926fa7
Create Date: 2026-08-06

"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "4c1f9ab7d2e0"
down_revision: str | None = "323733926fa7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ENUM_NAME = "email_type"
_NEW_VALUE = "email_changed_notice"


def upgrade() -> None:
    """Add ``email_changed_notice`` to the email-type enum."""
    # IF NOT EXISTS makes this safe to re-run against a database where the
    # value was added by hand during development.
    op.execute("COMMIT")
    op.execute(f"ALTER TYPE {_ENUM_NAME} ADD VALUE IF NOT EXISTS '{_NEW_VALUE}'")


def downgrade() -> None:
    """Remove the rows using the new label, leaving the label itself.

    See the module docstring: Postgres cannot drop an enum member, and
    recreating the type to lose one label would be far more disruptive than
    keeping it.
    """
    op.execute(f"DELETE FROM email_logs WHERE email_type = '{_NEW_VALUE}'")
