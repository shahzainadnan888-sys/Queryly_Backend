"""Move property imagery into its own table, and drop the placeholder URLs.

``properties.thumbnail`` and ``properties.gallery`` held **URLs into a
random-image service**. Every listing in the catalogue therefore rendered a
photograph of somewhere real that had nothing whatever to do with it. Those two
columns go, and with them every one of those URLs; imagery now lives in
``property_images``, one row per photograph, keyed to exactly one listing.

The API contract is unchanged. ``thumbnail`` and ``gallery`` are still what a
client reads — they are now *derived* from this table, the primary image and
the rest of the gallery respectively, rather than stored alongside it. A
listing with no photographs answers ``null`` and ``[]``, which is the honest
answer and the one the client already renders its own artwork for.

``properties.owner_user_id`` is new: it records which account manages a
listing, and therefore who may add or remove its photographs. It is nullable,
and every seeded listing starts ``NULL`` — nobody has claimed the catalogue —
which means only an administrator can act on those. That is the safe default;
"nobody owns it" must not read as "anybody may edit it".

**The downgrade cannot bring the placeholder URLs back**, and does not try. It
restores the two columns empty. Anything uploaded while this was live is left
in the object store, unreferenced, rather than deleted by a schema change.

Revision ID: d4a2c81f6b73
Revises: c3f7a91d84be
Create Date: 2026-08-11

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d4a2c81f6b73"
down_revision: str | None = "c3f7a91d84be"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the image table, add the owner column and drop the URL columns."""
    op.create_table(
        "property_images",
        sa.Column("property_id", sa.UUID(), nullable=False),
        sa.Column("storage_key", sa.String(length=512), nullable=False),
        sa.Column("is_primary", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default="0", nullable=False),
        sa.Column("content_type", sa.String(length=100), nullable=False),
        sa.Column("size_bytes", sa.Integer(), server_default="0", nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=True),
        sa.Column("alt_text", sa.String(length=255), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "size_bytes >= 0", name=op.f("ck_property_images_size_bytes_non_negative")
        ),
        sa.CheckConstraint(
            "sort_order >= 0", name=op.f("ck_property_images_sort_order_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["property_id"],
            ["properties.id"],
            name=op.f("fk_property_images_property_id_properties"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_property_images")),
        sa.UniqueConstraint("storage_key", name=op.f("uq_property_images_storage_key")),
    )
    op.create_index("ix_property_images_property_id", "property_images", ["property_id"])
    op.create_index(
        "ix_property_images_property_order",
        "property_images",
        ["property_id", "sort_order", "created_at"],
    )
    # One lead image per listing, enforced by the database rather than by the
    # service alone: two concurrent uploads must not both win the slot.
    op.create_index(
        "uq_property_images_one_primary",
        "property_images",
        ["property_id"],
        unique=True,
        postgresql_where=sa.text("is_primary"),
    )

    op.add_column("properties", sa.Column("owner_user_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        op.f("fk_properties_owner_user_id_users"),
        "properties",
        "users",
        ["owner_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_properties_owner_user_id", "properties", ["owner_user_id"])

    # Dropping these is what removes the placeholder imagery: the URLs lived
    # nowhere else, so there is nothing left to clean up afterwards.
    op.drop_column("properties", "gallery")
    op.drop_column("properties", "thumbnail")


def downgrade() -> None:
    """Restore the two URL columns, empty, and remove the image table."""
    op.add_column(
        "properties",
        sa.Column("thumbnail", sa.String(length=500), nullable=True),
    )
    op.add_column(
        "properties",
        sa.Column(
            "gallery",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )

    op.drop_index("ix_properties_owner_user_id", table_name="properties")
    op.drop_constraint(op.f("fk_properties_owner_user_id_users"), "properties", type_="foreignkey")
    op.drop_column("properties", "owner_user_id")

    op.drop_index("uq_property_images_one_primary", table_name="property_images")
    op.drop_index("ix_property_images_property_order", table_name="property_images")
    op.drop_index("ix_property_images_property_id", table_name="property_images")
    op.drop_table("property_images")
