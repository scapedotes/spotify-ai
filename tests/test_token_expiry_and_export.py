"""Regression tests for two production 500s found on the AWS deployment.

1. ``GET /api/spotify/me`` raised ``TypeError: can't compare offset-naive and
   offset-aware datetimes`` — the OAuth row is written naive UTC but read back
   aware from a ``TIMESTAMP WITH TIME ZONE`` column.
2. ``GET /api/gdpr/data`` raised ``TypeError: Object of type datetime is not
   JSON serializable`` — row values were handed straight to ``JSONResponse``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from spotify_ai.api import gdpr_routes, spotify_routes


# ── 1. token expiry comparison ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_spotify_me_handles_timezone_aware_expiry(monkeypatch):
    """An aware, already-expired token must produce 401, not a TypeError."""
    expired = datetime.now(UTC) - timedelta(hours=1)
    stored = SimpleNamespace(
        access_token="old", refresh_token="", expires_at=expired, token_type="Bearer"
    )

    async def _fake_stored(db):  # noqa: ANN001
        return stored

    monkeypatch.setattr(spotify_routes, "_get_stored_token", _fake_stored)

    with pytest.raises(HTTPException) as exc:
        await spotify_routes.spotify_me(db=None)

    assert exc.value.status_code == 401
    assert "expired" in exc.value.detail.lower()


@pytest.mark.asyncio
async def test_spotify_me_handles_naive_expiry(monkeypatch):
    """A naive expiry (the write-side spelling) is treated as UTC, not fatal."""
    expired = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1)
    stored = SimpleNamespace(
        access_token="old", refresh_token="", expires_at=expired, token_type="Bearer"
    )

    async def _fake_stored(db):  # noqa: ANN001
        return stored

    monkeypatch.setattr(spotify_routes, "_get_stored_token", _fake_stored)

    with pytest.raises(HTTPException) as exc:
        await spotify_routes.spotify_me(db=None)

    assert exc.value.status_code == 401


def test_as_utc_normalises_both_spellings():
    naive = datetime(2026, 11, 9, 12, 0, 0)
    aware = datetime(2026, 11, 9, 12, 0, 0, tzinfo=UTC)
    assert spotify_routes._as_utc(naive) == aware
    assert spotify_routes._as_utc(aware) == aware
    assert spotify_routes._as_utc(None) is None
    # A non-UTC aware value is converted, not relabelled.
    stockholm = timezone(timedelta(hours=1))
    assert (
        spotify_routes._as_utc(datetime(2026, 11, 9, 13, 0, tzinfo=stockholm)) == aware
    )


# ── 2. GDPR export serialisation ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_gdpr_export_serialises_datetime_rows(monkeypatch):
    """Rows containing datetime values must serialise instead of raising."""
    row_time = datetime(2026, 11, 9, 10, 30, tzinfo=UTC)

    class _FakeResult:
        def fetchall(self):
            return [SimpleNamespace(_mapping={"id": 1, "played_at": row_time})]

    class _FakeSession:
        async def execute(self, *_args, **_kwargs):
            return _FakeResult()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

    def _fake_factory():
        return _FakeSession()

    async def _all_tables_exist(_session, _table):  # noqa: ANN001
        return True

    monkeypatch.setattr(gdpr_routes, "async_session_factory", _fake_factory)
    monkeypatch.setattr(gdpr_routes, "_table_exists", _all_tables_exist)

    response = await gdpr_routes.export_gdpr_data()

    assert response.status_code == 200
    body = response.body.decode()
    assert "2026-11-09T10:30:00" in body  # the datetime made it out
    assert "played_at" in body
