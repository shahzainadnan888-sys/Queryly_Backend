"""Generic asynchronous repository implementing the repository pattern.

Feature repositories subclass :class:`BaseRepository`, bind it to a concrete
model and add only the queries specific to their aggregate. Everything that is
not aggregate-specific — CRUD, pagination, sorting, filtering, search and bulk
operations — lives here so it is written once.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

from sqlalchemy import Select, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError
from app.core.logging import get_logger
from app.models.base import Base
from app.repositories.filters import (
    FilterCondition,
    apply_filters,
    build_search_clause,
)
from app.schemas.pagination import Page, PaginationParams
from app.utils.pagination import apply_pagination, apply_sorting

log = get_logger(__name__)

#: Shape accepted wherever a repository takes filters.
type Filters = Mapping[str, Any] | Sequence[FilterCondition] | None


class BaseRepository[ModelT: Base]:
    """Reusable CRUD data-access layer for a single ORM model.

    Subclasses bind :attr:`model` and may narrow the surface they expose by
    declaring :attr:`searchable_fields`, :attr:`sortable_fields` and
    :attr:`filterable_fields`.
    """

    model: type[ModelT]

    #: Text columns scanned by :meth:`search`.
    searchable_fields: ClassVar[tuple[str, ...]] = ()
    #: Columns clients may sort on; ``None`` allows every mapped column.
    sortable_fields: ClassVar[set[str] | None] = None
    #: Columns clients may filter on; ``None`` allows every mapped column.
    filterable_fields: ClassVar[set[str] | None] = None
    #: Column used to order results when the caller does not choose one.
    default_order_by: ClassVar[str] = "created_at"
    #: Whether the default ordering is descending (newest first).
    default_order_desc: ClassVar[bool] = True

    def __init__(self, session: AsyncSession, model: type[ModelT] | None = None) -> None:
        """Bind the repository to a session and a model.

        Args:
            session: Active async session used for every statement.
            model: Model class handled by this repository. Optional when the
                subclass declares a class-level ``model`` attribute.

        Raises:
            TypeError: If no model is available.
        """
        resolved = model or getattr(type(self), "model", None)
        if resolved is None:
            raise TypeError(f"{type(self).__name__} requires a bound model.")
        self.session = session
        self.model = resolved

    # ------------------------------------------------------------------
    # Query building
    # ------------------------------------------------------------------
    def _select(self) -> Select[tuple[ModelT]]:
        """Return the base ``SELECT`` statement for the bound model."""
        return select(self.model)

    def _filtered(self, filters: Filters = None) -> Select[tuple[ModelT]]:
        """Return a statement narrowed by ``filters``.

        Args:
            filters: Equality mapping or explicit filter conditions.

        Returns:
            The filtered statement.
        """
        return apply_filters(self._select(), self.model, filters, allowed=self.filterable_fields)

    def _ordered(self, statement: Select[Any], params: PaginationParams | None) -> Select[Any]:
        """Apply caller-requested sorting, falling back to the default order.

        Args:
            statement: Statement to order.
            params: Pagination parameters carrying the sort request.

        Returns:
            The ordered statement.
        """
        if params is not None and params.sort_by:
            return apply_sorting(statement, params, model=self.model, allowed=self.sortable_fields)
        column = getattr(self.model, self.default_order_by, None)
        if column is None:
            return statement
        return statement.order_by(column.desc() if self.default_order_desc else column.asc())

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------
    async def get(self, entity_id: Any) -> ModelT | None:
        """Return a row by primary key, or ``None`` when it does not exist."""
        return await self.session.get(self.model, entity_id)

    async def get_or_raise(self, entity_id: Any) -> ModelT:
        """Return a row by primary key or fail.

        Args:
            entity_id: Primary key to look up.

        Returns:
            The matching instance.

        Raises:
            NotFoundError: If no row carries that primary key.
        """
        instance = await self.get(entity_id)
        if instance is None:
            raise NotFoundError(f"{self.model.__name__} '{entity_id}' was not found.")
        return instance

    async def get_by(self, **filters: Any) -> ModelT | None:
        """Return the first row matching the given equality filters."""
        result = await self.session.execute(self._filtered(filters).limit(1))
        return result.scalar_one_or_none()

    async def get_many(self, entity_ids: Sequence[uuid.UUID | Any]) -> Sequence[ModelT]:
        """Return every row whose primary key is in ``entity_ids``.

        Args:
            entity_ids: Primary keys to fetch.

        Returns:
            The matching rows, in unspecified order.
        """
        if not entity_ids:
            return []
        primary_key = self._primary_key_column()
        result = await self.session.execute(self._select().where(primary_key.in_(list(entity_ids))))
        return result.scalars().all()

    async def list(
        self,
        *,
        filters: Filters = None,
        limit: int | None = None,
        offset: int | None = None,
        order: bool = True,
    ) -> Sequence[ModelT]:
        """Return rows matching the given filters.

        Args:
            filters: Filters applied to the query.
            limit: Optional maximum number of rows.
            offset: Optional number of rows to skip.
            order: Whether to apply the repository's default ordering.

        Returns:
            The matching rows.
        """
        statement = self._filtered(filters)
        if order:
            statement = self._ordered(statement, None)
        if offset is not None:
            statement = statement.offset(offset)
        if limit is not None:
            statement = statement.limit(limit)
        result = await self.session.execute(statement)
        return result.scalars().all()

    async def list_all(self, *, filters: Filters = None) -> Sequence[ModelT]:
        """Return every row matching ``filters``, ordered by the default column."""
        return await self.list(filters=filters)

    async def paginate(
        self,
        params: PaginationParams,
        *,
        filters: Filters = None,
    ) -> Page[ModelT]:
        """Return a page of rows together with its pagination metadata.

        Args:
            params: Validated pagination parameters.
            filters: Filters applied to the query.

        Returns:
            A :class:`~app.schemas.pagination.Page` of model instances.
        """
        base = self._filtered(filters)
        total = await self._count_for(base)
        statement = apply_pagination(self._ordered(base, params), params)
        result = await self.session.execute(statement)
        return Page.create(
            result.scalars().all(),
            page=params.page,
            page_size=params.page_size,
            total_items=total,
        )

    async def search(
        self,
        term: str,
        params: PaginationParams,
        *,
        filters: Filters = None,
    ) -> Page[ModelT]:
        """Return a page of rows matching a free-text ``term``.

        The term is matched case-insensitively against
        :attr:`searchable_fields`; a blank term degrades to a plain paginated
        listing.

        Args:
            term: Free-text search term.
            params: Validated pagination parameters.
            filters: Additional filters combined with the search clause.

        Returns:
            A page of matching instances.
        """
        base = self._filtered(filters)
        clause = build_search_clause(self.model, term, self.searchable_fields)
        if clause is not None:
            base = base.where(clause)

        total = await self._count_for(base)
        statement = apply_pagination(self._ordered(base, params), params)
        result = await self.session.execute(statement)
        return Page.create(
            result.scalars().all(),
            page=params.page,
            page_size=params.page_size,
            total_items=total,
        )

    async def count(self, *, filters: Filters = None) -> int:
        """Return the number of rows matching the given filters."""
        return await self._count_for(self._filtered(filters))

    async def exists(self, **filters: Any) -> bool:
        """Return ``True`` when at least one row matches the filters.

        Implemented as a ``LIMIT 1`` probe rather than a count so the database
        can stop scanning at the first hit.
        """
        result = await self.session.execute(
            self._filtered(filters).with_only_columns(self._primary_key_column()).limit(1)
        )
        return result.first() is not None

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------
    async def create(self, **values: Any) -> ModelT:
        """Insert a new row and return the flushed instance.

        Args:
            **values: Column values of the new row.

        Returns:
            The persisted model instance.
        """
        instance = self.model(**values)
        return await self.add(instance)

    async def add(self, instance: ModelT) -> ModelT:
        """Persist an already constructed instance and return it."""
        self.session.add(instance)
        await self.session.flush()
        await self.session.refresh(instance)
        return instance

    async def bulk_create(self, rows: Sequence[Mapping[str, Any]]) -> Sequence[ModelT]:
        """Insert several rows in a single flush.

        Args:
            rows: One mapping of column values per row.

        Returns:
            The persisted instances.
        """
        if not rows:
            return []
        instances = [self.model(**dict(row)) for row in rows]
        self.session.add_all(instances)
        await self.session.flush()
        return instances

    async def update(self, instance: ModelT, **values: Any) -> ModelT:
        """Apply attribute updates to an instance and flush them.

        Unknown attribute names are ignored so that partial update payloads can
        be forwarded verbatim.

        Args:
            instance: Managed instance to update.
            **values: Attributes to overwrite.

        Returns:
            The updated instance.
        """
        for field, value in values.items():
            if hasattr(instance, field):
                setattr(instance, field, value)
        await self.session.flush()
        await self.session.refresh(instance)
        return instance

    async def update_by_id(self, entity_id: Any, **values: Any) -> ModelT | None:
        """Update a row by primary key and return it, or ``None`` if absent."""
        instance = await self.get(entity_id)
        if instance is None:
            return None
        return await self.update(instance, **values)

    async def update_where(self, filters: Mapping[str, Any], **values: Any) -> int:
        """Apply a bulk update and return the number of affected rows.

        Args:
            filters: Equality filters selecting the rows to update.
            **values: Column values to write.

        Returns:
            The number of updated rows.
        """
        if not values:
            return 0
        statement = update(self.model).values(**values)
        for field, value in filters.items():
            column = getattr(self.model, field, None)
            if column is not None:
                statement = statement.where(column == value)
        result = await self.session.execute(statement.execution_options(synchronize_session=False))
        return int(getattr(result, "rowcount", 0) or 0)

    # ------------------------------------------------------------------
    # Delete
    # ------------------------------------------------------------------
    async def delete(self, instance: ModelT) -> None:
        """Delete a managed instance."""
        await self.session.delete(instance)
        await self.session.flush()

    async def delete_by_id(self, entity_id: Any) -> bool:
        """Delete a row by primary key.

        Args:
            entity_id: Primary key of the row to delete.

        Returns:
            ``True`` when a row was deleted.
        """
        instance = await self.get(entity_id)
        if instance is None:
            return False
        await self.delete(instance)
        return True

    async def bulk_delete(self, entity_ids: Sequence[Any]) -> int:
        """Delete every row whose primary key is in ``entity_ids``.

        Args:
            entity_ids: Primary keys to delete.

        Returns:
            The number of deleted rows.
        """
        if not entity_ids:
            return 0
        statement = delete(self.model).where(self._primary_key_column().in_(list(entity_ids)))
        result = await self.session.execute(statement.execution_options(synchronize_session=False))
        return int(getattr(result, "rowcount", 0) or 0)

    async def delete_where(self, **filters: Any) -> int:
        """Delete every row matching the equality filters and return the count."""
        statement = delete(self.model)
        for field, value in filters.items():
            column = getattr(self.model, field, None)
            if column is not None:
                statement = statement.where(column == value)
        result = await self.session.execute(statement.execution_options(synchronize_session=False))
        return int(getattr(result, "rowcount", 0) or 0)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _primary_key_column(self) -> Any:
        """Return the single-column primary key of the bound model.

        Raises:
            TypeError: If the model uses a composite primary key.
        """
        # SQLAlchemy types `Table.primary_key` as a plain iterable of columns
        # even though it is a PrimaryKeyConstraint, so it is iterated directly
        # rather than through the `.columns` collection the runtime also has.
        primary_key = list(self.model.__table__.primary_key)
        if len(primary_key) != 1:
            raise TypeError(f"{self.model.__name__} does not have a single-column primary key.")
        return next(iter(primary_key))

    async def _count_for(self, statement: Select[Any]) -> int:
        """Return the number of rows the given statement would produce."""
        counted = select(func.count()).select_from(statement.order_by(None).subquery())
        result = await self.session.execute(counted)
        return int(result.scalar_one())


__all__ = ["BaseRepository", "Filters"]
