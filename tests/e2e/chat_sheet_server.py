"""F-1's browser-test server: the shell, and nothing that needs a rail.

``create_app()``'s lifespan builds the chat services, which load the embedding
model (~70 s) and the LLM rails.  The layer's browser tests talk to
``/api/chat/*`` through Playwright's route interception — the *client* is what
is under test, not the answer — so none of that is used.  What they do need is
the real shell (``base.html``, ``partials/_chat_sheet.html``, the static files)
rendered against the live database, because the swipe test acts on a real track
row and the scroll test needs a page that scrolls.

So this is the pages router, the static mount, and the app-state the templates
read — with ``chat_services`` explicitly absent, so a test that accidentally
reaches a rail fails loudly here instead of loading a model.
"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from spotify_ai.config.settings import Settings
from spotify_ai.web import pages

STATIC_DIR = Path(pages.__file__).resolve().parent / "static"


def build() -> FastAPI:
    """The app ``uvicorn tests.e2e.chat_sheet_server:build --factory`` serves."""
    app = FastAPI()
    app.state.session_settings = Settings()
    app.state.db_available = True
    app.state.chat_services = None
    app.state.queue_playback_enabled = False
    app.state.spotify_scope_report = None
    app.include_router(pages.router)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    return app
