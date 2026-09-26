"""The app lifespan must not start background jobs while tests run.

The learning scheduler calls Spotify, LiteLLM and Cloud SQL on a timer.  If the
test suite starts it, results depend on the network and the run can hang; the
suite therefore pins LEARNING_SCHEDULER_ENABLED=false in conftest.py and these
tests hold that guarantee in place.
"""

from fastapi.testclient import TestClient

from spotify_ai.api.main import create_app


def test_scheduler_is_disabled_under_tests():
    app = create_app()
    with TestClient(app):
        assert app.state.learning_scheduler is not None
        assert app.state.learning_scheduler.enabled is False


def test_lifespan_still_serves_requests_with_the_scheduler_off():
    app = create_app()
    with TestClient(app) as client:
        resp = client.get("/api/system/scheduler")
    assert resp.status_code in (200, 401)


def test_no_background_task_survives_shutdown():
    app = create_app()
    with TestClient(app):
        pass
    scheduler = app.state.learning_scheduler
    assert scheduler is None or getattr(scheduler, "_task", None) is None
