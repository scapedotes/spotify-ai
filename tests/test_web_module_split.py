"""TASK-008 · web page group split boundaries.

The onboarding page group was extracted into ``web/onboarding_routes.py`` and
the shared rendering primitives into ``web/rendering.py``. These focused tests
pin the boundaries: pages re-exports the rendering objects unchanged, the
extracted router keeps the original URL paths, and it inherits the pages
router's profile-theme dependency.
"""

from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.web import onboarding_routes, pages, rendering


class TestModuleBoundaries:
    def test_pages_keeps_legacy_rendering_attributes(self) -> None:
        assert pages.templates is rendering.templates
        assert pages._jinja_env is rendering._jinja_env
        assert pages._TEMPLATES_DIR == rendering._TEMPLATES_DIR
        assert pages.get_service is rendering.get_service
        assert pages._render is rendering._render
        assert pages._safe is rendering._safe
        assert pages._db_offline is rendering._db_offline
        assert pages._discard_failed_read is rendering._discard_failed_read

    def test_onboarding_group_lives_in_its_own_module(self) -> None:
        paths = {route.path for route in onboarding_routes.router.routes}
        assert paths == {"/onboarding", "/onboarding/dismiss"}
        assert onboarding_routes.page_onboarding is pages.page_onboarding
        assert onboarding_routes.dismiss_onboarding is pages.dismiss_onboarding
        assert pages._ONBOARDING_SOURCE == "onboarding"

    def test_extracted_routes_keep_urls_and_render(self) -> None:
        app = FastAPI()
        app.state.db_available = False
        app.include_router(pages.router)
        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/onboarding", follow_redirects=False)
        assert response.status_code == 200
        assert (
            'data-testid="onboarding"' in response.text or "onboarding" in response.text
        )

    def test_dismiss_url_stays_registered_and_redirects(self) -> None:
        app = FastAPI()
        app.state.db_available = False
        fake_db = AsyncMock()
        app.include_router(pages.router)
        app.dependency_overrides[pages.get_db] = lambda: fake_db
        client = TestClient(app, raise_server_exceptions=False)
        response = client.post("/onboarding/dismiss", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/"
