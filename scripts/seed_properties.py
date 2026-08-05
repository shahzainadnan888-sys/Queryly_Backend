#!/usr/bin/env python
"""Load the mock property catalogue into the database.

Idempotent: a catalogue that already holds listings is left alone, so this can
run on every deploy of a development environment without multiplying the rows.

Run as a module so that ``app`` resolves on the import path::

    uv run python -m scripts.seed_properties
    uv run python -m scripts.seed_properties --force   # replace what is there
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from app.core.config import settings
from app.core.database import close_database, db_manager, init_database
from app.core.logging import get_logger, setup_logging
from app.repositories.property_repository import PropertyRepository
from app.services.property_service import PropertyService

log = get_logger(__name__)


async def seed(*, force: bool) -> int:
    """Write the catalogue and report how many rows were created.

    Args:
        force: Replace an existing catalogue instead of leaving it alone.

    Returns:
        The number of listings written.
    """
    await init_database()
    try:
        # The context manager commits on a clean exit and rolls back on an
        # exception, so a partially written catalogue is never left behind.
        async with db_manager.session() as session:
            service = PropertyService(PropertyRepository(session))
            return await service.seed_catalogue(force=force)
    finally:
        await close_database()


def main() -> int:
    """Parse the arguments, run the seed and report the outcome.

    Returns:
        A process exit code.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--force",
        action="store_true",
        help="Delete the existing catalogue first. Removes any visit booked against it.",
    )
    args = parser.parse_args()

    setup_logging(settings)
    written = asyncio.run(seed(force=args.force))

    if written:
        print(f"Seeded {written} properties.")
    else:
        print("Catalogue already populated; nothing written. Use --force to replace it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
