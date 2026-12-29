"""Write through one Session, also used by AsyncSession.run_sync."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeVar

import sqlalchemy as sa
import sqlalchemy.exc
from sqlalchemy.dialects import postgresql, sqlite

from ._query import one_row_or_none
from .exceptions import UnknownFieldError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from sqlalchemy.orm import Session

T = TypeVar("T")


def _find_or_insert(
    session: Session,
    model: type[T],
    lookup: sa.Select[Any],
    values: Mapping[str, Any],
) -> tuple[T, bool]:
    def find() -> T | None:
        return one_row_or_none(session.scalars(lookup).unique(), model.__name__)

    found = find()
    if found is not None:
        return found, False
    # begin_nested first flushes pending work. A failure there belongs to
    # the caller, so only catch errors inside the savepoint.
    savepoint = session.begin_nested()
    try:
        with savepoint:
            instance = model(**values)
            session.add(instance)
            session.flush()
    except sa.exc.IntegrityError:
        # A concurrent insert can win between the read and the insert.
        # Only recover if the exact lookup now finds the row.
        found = find()
        if found is None:
            raise
        return found, False
    return instance, True


def find_or_write(  # noqa: PLR0913
    session: Session,
    model: type[T],
    lookup: sa.Select[Any],
    fields: Mapping[str, Any],
    defaults: Mapping[str, Any] | None,
    *,
    update: bool,
) -> tuple[T, bool]:
    changes = defaults or {}
    if fields.keys() & changes.keys():
        message = "Lookup fields cannot also be defaults"
        raise ValueError(message)
    if update:
        lookup = lookup.with_for_update().execution_options(populate_existing=True)
    instance, created = _find_or_insert(session, model, lookup, {**fields, **changes})
    if update and not created:
        _assign(session, instance, changes)
    return instance, created


def _assign(session: Session, instance: object, changes: Mapping[str, Any]) -> None:
    for key in changes:
        if not hasattr(type(instance), key):
            raise UnknownFieldError(type(instance).__name__, key)
    for key, value in changes.items():
        setattr(instance, key, value)
    session.flush()


def upsert(
    session: Session,
    model: type[T],
    rows: Sequence[Mapping[str, Any]],
    conflict: Sequence[str],
    update: Sequence[str],
) -> int:
    if not rows:
        return 0
    if (
        not conflict
        or isinstance(conflict, str)
        or isinstance(update, str)
        or set(conflict).intersection(update)
    ):
        message = "Name a conflict key and separate columns to update"
        raise ValueError(message)
    names = rows[0].keys()
    if not set(conflict).union(update) <= names or any(
        row.keys() != names for row in rows
    ):
        message = "Every row must have the same columns including the conflict and update fields"
        raise ValueError(message)
    mapper = sa.inspect(model, raiseerr=True)
    for name in names:
        if name not in mapper.column_attrs:
            raise UnknownFieldError(model.__name__, name)

    dialect = session.get_bind(mapper=model).dialect.name
    if dialect in {"sqlite", "postgresql"}:
        table = mapper.local_table
        columns = {name: mapper.column_attrs[name].columns[0] for name in names}
        insert = (
            sqlite.insert(table) if dialect == "sqlite" else postgresql.insert(table)
        )
        keys = [columns[name] for name in conflict]
        statement = (
            insert.on_conflict_do_update(
                index_elements=keys,
                set_={
                    columns[name]: insert.excluded[columns[name].key] for name in update
                },
            )
            if update
            else insert.on_conflict_do_nothing(index_elements=keys)
        )
        session.flush()
        session.execute(
            statement,
            [{columns[name].key: value for name, value in row.items()} for row in rows],
        )
    else:
        # ON DUPLICATE KEY UPDATE can match a different unique key. Look up
        # only the requested fields on databases without a conflict target.
        for row in rows:
            lookup = (
                sa.select(model)
                .filter_by(**{key: row[key] for key in conflict})
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            instance, created = _find_or_insert(session, model, lookup, row)
            if not created and update:
                _assign(session, instance, {name: row[name] for name in update})
    return len(rows)
