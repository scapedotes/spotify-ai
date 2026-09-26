"""E2E tests for the Audio Visualizer & Audio Feature Playground page."""

from fastapi.testclient import TestClient
from spotify_ai.api.main import create_app


class TestVisualizerPage:
    @classmethod
    def setup_class(cls):
        cls.app = create_app()
        cls.client = TestClient(cls.app)

    def test_page_title_and_elements(self):
        resp = self.client.get("/visualizer")
        assert resp.status_code == 200
        text = resp.text
        assert "Audio Visualizer" in text
        assert "visualizer-canvas" in text
        assert "play-btn" in text
        assert "slider-energy" in text
        assert "slider-valence" in text
        assert "slider-tempo" in text

    def test_navigation_link_present(self):
        resp = self.client.get("/")
        assert resp.status_code == 200
        assert 'href="/visualizer"' in resp.text
