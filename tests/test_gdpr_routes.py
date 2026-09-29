"""Tests for GDPR data retention and privacy endpoints.

Uses FastAPI TestClient with a mocked database session so no real
database is required.
"""

import pytest
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from spotify_ai.services.data_lifecycle import ErasureReport


def _report() -> ErasureReport:
    """A completed erasure, as the service hands it to the route."""
    at = datetime(2026, 9, 29, 12, 0, tzinfo=UTC)
    return ErasureReport(
        audit_id=11,
        scope="all",
        status="completed",
        tables_cleared=3,
        rows_deleted={"a": 2, "b": 1, "c": 0},
        requested_at=at,
        finished_at=at,
    )


async def _fake_erasure(**kwargs):
    """Stands in for ``request_erasure`` so the route test never touches a database."""
    return _report()


@pytest.fixture
def _mock_db_session():
    """Shared mock session mimicking a healthy database."""

    class MockRow:
        _mapping = {"id": 1, "name": "test"}

    class MockResult:
        def fetchall(self):
            return [MockRow()]

        def scalar(self):
            return True

    class MockSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def execute(self, stmt, *args, **kwargs):
            return MockResult()

        def begin(self):
            return self

    class MockSessionFactory:
        def __call__(self):
            return MockSession()

    return MockSessionFactory


@pytest.fixture
def client(_mock_db_session):
    """FastAPI TestClient with mocked GDPR services."""
    import spotify_ai.api.gdpr_routes as gdpr_module

    gdpr_module.async_session_factory = _mock_db_session()
    from spotify_ai.api.main import create_app

    app = create_app()
    return TestClient(app)


class TestGDPREndpoints:
    """Verify GDPR endpoints exist and return expected shapes."""

    def test_gdpr_data_export_route_exists(self, client):
        """GET /api/gdpr/data returns 200."""
        resp = client.get("/api/gdpr/data")
        assert resp.status_code == 200

    def test_gdpr_data_delete_route_exists(self, client, monkeypatch):
        """DELETE /api/gdpr/data returns 200."""
        import spotify_ai.api.gdpr_routes as gdpr_module

        monkeypatch.setattr(gdpr_module, "request_erasure", _fake_erasure)
        resp = client.delete("/api/gdpr/data")
        assert resp.status_code == 200

    def test_gdpr_export_success_shape(self, client, monkeypatch):
        """When DB is available, export returns expected JSON structure."""

        class MockRow:
            _mapping = {"id": 1, "name": "test"}

        class MockResult:
            def fetchall(self):
                return [MockRow()]

            def scalar(self):
                return True

        class MockSession:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def execute(self, stmt, *args, **kwargs):
                return MockResult()

        class MockSessionFactory:
            def __call__(self):
                return MockSession()

        import spotify_ai.api.gdpr_routes as gdpr_module

        monkeypatch.setattr(gdpr_module, "async_session_factory", MockSessionFactory())

        resp = client.get("/api/gdpr/data")
        assert resp.status_code == 200
        data = resp.json()
        assert "exported_at" in data
        assert "total_rows" in data
        assert "tables_included" in data
        assert "data" in data
        assert isinstance(data["data"], dict)

    def test_gdpr_delete_success_shape(self, client, monkeypatch):
        """The response carries the audit row and the counts that prove it."""

        import spotify_ai.api.gdpr_routes as gdpr_module

        monkeypatch.setattr(gdpr_module, "request_erasure", _fake_erasure)

        resp = client.delete("/api/gdpr/data")
        assert resp.status_code == 200
        data = resp.json()
        assert "deleted_at" in data
        assert data["tables_cleared"] == 3
        assert data["rows_deleted"] == 3
        assert data["audit_id"] == 11
        assert data["audit_written_at"].startswith("2026-09-29")
        assert data["status"] == "all data deleted"

    def test_gdpr_delete_refuses_when_the_audit_table_is_missing(
        self, client, monkeypatch
    ):
        """No audit row, no deletion: the endpoint refuses instead of erasing blind."""
        import spotify_ai.api.gdpr_routes as gdpr_module
        from spotify_ai.services.data_lifecycle import ErasureAuditUnavailable

        async def refuse(**kwargs):
            raise ErasureAuditUnavailable(
                "lifecycle.data_erasure_log does not exist; refusing to erase"
            )

        monkeypatch.setattr(gdpr_module, "request_erasure", refuse)

        resp = client.delete("/api/gdpr/data")
        assert resp.status_code == 503
        assert "does not exist" in resp.json()["detail"]

    def test_gdpr_export_empty_tables(self, client, monkeypatch):
        """Tables that don't exist appear as empty lists."""

        class MockResultExists:
            def scalar(self):
                return False

        class MockSession:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def execute(self, stmt, *args, **kwargs):
                return MockResultExists()

        class MockSessionFactory:
            def __call__(self):
                return MockSession()

        import spotify_ai.api.gdpr_routes as gdpr_module

        monkeypatch.setattr(gdpr_module, "async_session_factory", MockSessionFactory())

        resp = client.get("/api/gdpr/data")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_rows"] == 0

    def test_gdpr_router_tables_list_populated(self):
        """The _DATA_TABLES list contains expected tables."""
        import spotify_ai.api.gdpr_routes as gdpr_module

        assert "listening_history" in gdpr_module._DATA_TABLES
        assert "tracks" in gdpr_module._DATA_TABLES
        assert "conversation_memory" in gdpr_module._DATA_TABLES
        assert "spotify_tokens" in gdpr_module._DATA_TABLES
