"""Tests for the materialised-view refresh helper.

These run without a database: a fake connection records the SQL and can be told
to reject the ``CONCURRENTLY`` variant, which is exactly the situation on a view
that has no unique index.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

import pytest
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from spotify_ai.db import matviews


def refresh_views(
    connection: "FakeConnection",
    views: Sequence[str] = matviews.MATERIALIZED_VIEWS,
    *,
    concurrently: bool = True,
) -> dict[str, int]:
    """Call the helper under test with the fake connection cast to the real type."""
    return matviews.refresh_matviews(
        cast(Connection, connection), views, concurrently=concurrently
    )


class FakeSavepoint:
    """Stand-in for ``Connection.begin_nested()``."""

    def __init__(self) -> None:
        self.committed = False
        self.rolled_back = False

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


class FakeConnection:
    """Records executed statements and returns a fixed row count."""

    def __init__(self, *, reject_concurrently: bool = False, rows: int = 7) -> None:
        self.statements: list[str] = []
        self.savepoints: list[FakeSavepoint] = []
        self.reject_concurrently = reject_concurrently
        self.rows = rows

    def begin_nested(self) -> FakeSavepoint:
        savepoint = FakeSavepoint()
        self.savepoints.append(savepoint)
        return savepoint

    def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        sql = str(statement)
        self.statements.append(sql)
        if self.reject_concurrently and "CONCURRENTLY" in sql:
            raise SQLAlchemyError("cannot refresh concurrently: no unique index")
        if sql.startswith("SELECT count(*)"):
            return _ScalarResult(self.rows)
        return _ScalarResult(0)


class _ScalarResult:
    def __init__(self, value: int) -> None:
        self._value = value

    def scalar(self) -> int:
        return self._value


class TestRefreshMatviews:
    def test_concurrent_refresh_is_preferred(self) -> None:
        connection = FakeConnection()
        counts = refresh_views(connection)

        assert counts == dict.fromkeys(matviews.MATERIALIZED_VIEWS, 7)
        for view in matviews.MATERIALIZED_VIEWS:
            assert (
                f"REFRESH MATERIALIZED VIEW CONCURRENTLY {view}"
                in connection.statements
            )
        # Every concurrent attempt succeeded, so no savepoint was rolled back.
        assert all(savepoint.committed for savepoint in connection.savepoints)
        assert not any(savepoint.rolled_back for savepoint in connection.savepoints)

    def test_falls_back_to_locking_refresh(self) -> None:
        """No unique index: the concurrent attempt fails, the plain one runs."""
        connection = FakeConnection(reject_concurrently=True)
        counts = refresh_views(connection)

        assert counts == dict.fromkeys(matviews.MATERIALIZED_VIEWS, 7)
        for view in matviews.MATERIALIZED_VIEWS:
            assert f"REFRESH MATERIALIZED VIEW {view}" in connection.statements
        assert all(savepoint.rolled_back for savepoint in connection.savepoints)

    def test_concurrently_can_be_disabled(self) -> None:
        connection = FakeConnection()
        refresh_views(connection, concurrently=False)

        assert not any("CONCURRENTLY" in sql for sql in connection.statements)
        assert connection.savepoints == []

    def test_subset_of_views(self) -> None:
        connection = FakeConnection()
        counts = refresh_views(connection, ["daily_listening"])

        assert list(counts) == ["daily_listening"]
        assert connection.statements.count("SELECT count(*) FROM daily_listening") == 1

    def test_view_list_covers_the_analytics_views(self) -> None:
        assert matviews.MATERIALIZED_VIEWS == (
            "daily_listening",
            "artist_affinity",
            "hourly_patterns",
            "platform_usage",
        )


@pytest.mark.parametrize("view", matviews.MATERIALIZED_VIEWS)
def test_every_view_is_refreshable_by_name(view: str) -> None:
    connection = FakeConnection()
    refresh_views(connection, [view])
    assert any(view in sql for sql in connection.statements)
