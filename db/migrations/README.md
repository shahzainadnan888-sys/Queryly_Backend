# Database migrations

Alembic migrations for Queryly. The database URL and driver options are taken
from `app.core.config.settings`, so no credentials live in `alembic.ini`.

## Usage

```bash
# Create a new revision from the current ORM metadata
uv run alembic revision --autogenerate -m "add users table"

# Apply every pending migration
uv run alembic upgrade head

# Roll back the most recent migration
uv run alembic downgrade -1

# Inspect state
uv run alembic current
uv run alembic history --verbose
```

## Conventions

- Models must be imported from `app/models/__init__.py`; autogenerate only sees
  metadata that has been imported.
- Constraint names follow the naming convention declared in
  `app.core.database.NAMING_CONVENTION`, which keeps autogenerate diffs stable.
- Revision files are written to `db/migrations/versions/` and are formatted by
  `ruff` through the configured post-write hook.
