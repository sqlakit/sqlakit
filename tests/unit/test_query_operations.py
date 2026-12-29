from collections.abc import Iterator

import pytest
import sqlalchemy as sa
import sqlalchemy.event
import sqlalchemy.exc
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from sqlakit import BulkQueryError, Database, KeyLookupError, UnknownFieldError
from sqlakit.asyncio import Database as AsyncDatabase
from sqlakit.testing import assert_queries


class Base(DeclarativeBase):
    pass


class Author(Base):
    __tablename__ = "authors"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column("full_name", unique=True)
    posts: Mapped[list["Post"]] = relationship()


class Post(Base):
    __tablename__ = "posts"

    id: Mapped[int] = mapped_column(primary_key=True)
    author_id: Mapped[int] = mapped_column(sa.ForeignKey(Author.id))


def _seed(conn: sa.Connection) -> None:
    Base.metadata.create_all(conn)
    conn.execute(
        sa.insert(Author), [{"id": i, "full_name": n} for i, n in enumerate("abc", 1)]
    )
    conn.execute(sa.insert(Post), [{"author_id": i} for i in [1, 1, 1, 2, 3]])


@pytest.fixture
def db() -> Iterator[Database]:
    database = Database("sqlite://")
    with database.transaction() as conn:
        _seed(conn)
    yield database
    database.dispose()


def test_grouping_is_never_dropped_on_a_write_or_lookup(db: Database) -> None:
    with db.transaction(rollback=True):
        authors = db.query(Author)
        for query in (
            authors.select_from(Author),
            authors.with_select(authors.select.fetch(1)),
            authors.group_by(Author.id),
            authors.having(Author.id == 2),
            authors.group_by(Author.id).having(Author.id == 2),
        ):
            with pytest.raises(BulkQueryError):
                query.delete()
            with pytest.raises(BulkQueryError):
                query.update(name="changed")
            with pytest.raises(KeyLookupError):
                query.get(1)
        assert authors.count() == 3


def test_a_join_pages_authors_and_loads_every_post(db: Database) -> None:
    with db.connect():
        authors = db.query(Author).join(Author.posts).order_by(Author.id)
        assert authors.count() == 3
        first = authors.contains_eager(Author.posts).page(limit=2)
        assert first.total == 3
        with db.assert_queries(0):
            assert [len(row.posts) for row in first.items] == [3, 1]
        assert [row.id for row in authors.page(limit=2, offset=2).items] == [3]
        for page in [authors.page(limit=2, total=False), authors.cursor_page(limit=2)]:
            assert [row.id for row in page.items] == [1, 2]
            assert page.has_next
        second = authors.cursor_page(
            limit=2, cursor=authors.cursor_page(limit=2).next_cursor
        )
        assert [row.id for row in second.items] == [3]
        previous = authors.cursor_page(limit=2, cursor=second.previous_cursor)
        assert [row.id for row in previous.items] == [1, 2]


def test_joined_order_uses_each_parents_first_position(db: Database) -> None:
    with db.connect():
        q = db.query(Author).join(Post).order_by(Post.id.desc())
        assert [a.id for a in q.page(limit=2, offset=1).items] == [2, 1]


def test_page_bounds_checked_before_any_statement(db: Database) -> None:
    with db.connect(), db.assert_queries(0):
        q = db.query(Author).order_by(Author.id)
        for limit in (0, -1):
            with pytest.raises(ValueError):
                q.page(limit=limit, total=False)
            with pytest.raises(ValueError):
                q.cursor_page(limit=limit)
        with pytest.raises(ValueError):
            q.page(limit=1, offset=-1)


def test_sort_values_travel_with_the_cursor(db: Database) -> None:
    with db.connect(), db.assert_queries(2):
        query = db.query(Author).load_only(Author.id).order_by(Author.name)
        first = query.cursor_page(limit=1)
        assert "name" in sa.inspect(first.items[0]).unloaded
        assert query.cursor_page(limit=1, cursor=first.next_cursor).items[0].id == 2


def test_insert_and_update_by_unique_key(db: Database) -> None:
    with db.transaction():
        query = db.query(Author)
        author, created = query.get_or_create(name="d", defaults={"id": 4})
        assert created
        assert author.id == 4
        assert query.get_or_create(name="d", defaults={"id": 99}) == (author, False)
        assert query.update_or_create(id=4, defaults={"name": "new"}) == (author, False)
        assert author.name == "new"
        with pytest.raises(sa.exc.IntegrityError):
            query.get_or_create(id=5, defaults={"name": "new"})
        assert query.update_or_create(id=5, defaults={"name": "ok"})[1]
    with db.connect():
        assert db.query(Author).count() == 5


def test_savepoint_recovers_a_concurrent_insert(db: Database) -> None:
    with db.transaction() as conn:
        # Put the winning row in after the lookup and before the savepoint.
        @sa.event.listens_for(conn, "savepoint", once=True)
        def insert(connection: sa.Connection, _name: str | None) -> None:
            connection.execute(sa.insert(Author).values(id=9, name="winner"))

        row, created = db.query(Author).get_or_create(
            name="winner", defaults={"id": 10}
        )
        assert not created
        assert row.id == 9
        assert db.query(Author).count() == 4


def test_upsert_by_mapped_name_and_keep_existing_rows(db: Database) -> None:
    rows = [{"id": 1, "name": "updated"}, {"id": 4, "name": "d"}]
    with db.transaction():
        q = db.query(Author)
        assert q.upsert_many(rows, conflict=["id"], update=["name"]) == 2
        assert (
            q.upsert_many([{"id": 5, "name": "updated"}], conflict=["name"], update=[])
            == 1
        )
        assert q.upsert_many([], conflict=["id"], update=[]) == 0
        assert q.get_one(1).name == "updated"
        assert q.get(5) is None
        assert q.count() == 4
    with db.connect():
        assert db.query(Author).get_one(4).name == "d"


def test_invalid_writes_fail_before_the_first_row(db: Database) -> None:
    with db.transaction(), db.assert_queries(0):
        q = db.query(Author)
        with pytest.raises(ValueError):
            q.get_or_create()
        with pytest.raises(ValueError):
            q.update_or_create(id=1, defaults={"id": 2})
        with pytest.raises(UnknownFieldError):
            q.upsert_many([{"id": 1, "bad": 2}], conflict=["id"], update=["bad"])
        with pytest.raises(BulkQueryError):
            q.where(Author.id == 1).upsert_many([{"id": 2}], conflict=["id"], update=[])
        with pytest.raises(ValueError):
            q.upsert_many(
                [{"id": 1, "name": "a"}, {"id": 2}], conflict=["id"], update=["name"]
            )


def test_explain_keeps_parameters_bound_and_records_the_plan(db: Database) -> None:
    with db.connect(), db.recording() as recording:
        plan = db.query(Author).where(Author.name.in_(["alpha", "beta"])).explain()
    assert "SEARCH" in plan
    (statement,) = recording.statements
    assert "alpha" not in statement.sql
    assert statement.parameters == ("alpha", "beta")
    assert statement.plan == plan
    assert plan in recording.for_display().statements[0].sql


def test_failure_does_not_leave_a_timer_on_a_pooled_connection(db: Database) -> None:
    with db.connect() as conn, db.recording() as recording:
        with pytest.raises(sa.exc.OperationalError):
            conn.execute(sa.text("select * from absent"))
        conn.execute(sa.text("select 1"))
        assert not conn.info.get("sqlakit_started")
    assert [s.error for s in recording.statements] == ["OperationalError", None]
    assert "1 failed" in recording.summary()


def test_time_budget_covers_all_statements(db: Database) -> None:
    with db.connect():
        with (
            pytest.raises(AssertionError, match="ms of SQL"),
            db.assert_queries(max_duration_ms=0),
        ):
            db.query(Author).count()
        with assert_queries(1, using=db, max_duration_ms=10000):
            db.query(Author).count()
        with pytest.raises(ValueError), db.assert_queries(max_duration_ms=-1):
            pass


def test_failed_commit_closes_the_session(db: Database) -> None:
    with pytest.raises(sa.exc.IntegrityError), db.transaction():
        session = db.session
        session.add(Author(name="a"))
    assert not session.in_transaction()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_async_writes_explain_and_deferred_cursor() -> None:
    db = AsyncDatabase("sqlite+aiosqlite://")
    try:
        async with db.transaction() as conn:
            await conn.run_sync(_seed)
            query = db.query(Author)
            with db.assert_queries(1):
                page = (
                    await query.join(Post)
                    .load_only(Author.id)
                    .order_by(Author.name)
                    .cursor_page(limit=2)
                )
                assert [a.id for a in page.items] == [1, 2]
                assert page.has_next
            assert "SEARCH" in await query.where(Author.id == 2).explain()
            assert (await query.get_or_create(id=5, defaults={"name": "e"}))[1]
            assert not (
                await query.update_or_create(id=5, defaults={"name": "edited"})
            )[1]
            assert (
                await query.upsert_many(
                    [{"id": 5, "name": "done"}], conflict=["id"], update=["name"]
                )
                == 1
            )
        async with db.connect():
            assert (await db.query(Author).get_one(5)).name == "done"
        with pytest.raises(sa.exc.IntegrityError):
            async with db.transaction():
                session = db.session
                session.add(Author(name="a"))
        assert not session.in_transaction()
    finally:
        await db.dispose()
