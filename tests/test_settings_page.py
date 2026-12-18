"""S5 · the ``/settings`` page — the five sections that are actually configurable.

The acceptance rule this suite holds still: every control on the page either
calls the endpoint that owns its state or renders as a *labelled fact*.  So the
suite presses the HTTP surface with a stubbed session (the way the other page
suites here work) and checks, section by section:

* **LLM rails** — three rails, each starting out "not checked yet" and offering
  Test/Use that hit ``/api/system/llm*``; no rail claims a reachability nobody
  measured.
* **Ingest & sync** — the G-7 fragment, server-rendered, with its guarded
  ``Sync now`` (``hx-post`` to ``/ingest-health/sync-now`` into the panel);
  "could not read" and "nothing registered" render differently.
* **Spotify connection** — the broker's answer, with the token value itself
  never reaching the HTML, and a third, distinct answer for a read failure.
* **Memory & retention** — the H-9 windows stated read-only, with their module
  source named, and *no* toggle: there is nothing settable to fake.
* **Theme** — three links, ``aria-current`` on the one in force, honouring the
  same ``?theme=`` > cookie precedence the shell resolves.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from spotify_ai.db.session import get_db
from spotify_ai.services.spotify_scopes import REQUIRED_SCOPES
from spotify_ai.web import pages

GRANTED_SCOPE = " ".join(sorted(REQUIRED_SCOPES))

#: A token value planted in a "connected" fixture: the test fails if the page
#: echoes it back, which is how "the token is never rendered" stays true.
SECRET = "s3cr3t-access-token"


@pytest.fixture(autouse=True)
def _isolate_runtime_dir(tmp_path, monkeypatch):
    """Keep the runtime LLM selection file out of the owner's real config dir."""
    if hasattr(pages, "_settings"):
        monkeypatch.setattr(pages._settings, "runtime_dir", str(tmp_path))


def _make_app(
    session: Any = None,
    *,
    db_available: bool = True,
    token_reader: Any | None = None,
) -> TestClient:
    """The settings page alone: no database, no broker, just the route."""
    app = FastAPI()
    app.state.db_available = db_available
    app.include_router(pages.router)
    if session is not None:
        app.dependency_overrides[get_db] = lambda: session
    if token_reader is not None:
        app.dependency_overrides[pages.get_owner_token_reader] = lambda: token_reader
    return TestClient(app)


def _get(client: TestClient, path: str = "/settings") -> str:
    response = client.get(path)
    assert response.status_code == 200, f"GET {path} -> {response.status_code}"
    return response.text


def _session(
    rows: list[Any] | None = None, count_row: tuple[Any, ...] = (0, None)
) -> Any:
    """Answers the reads ``collect_health`` and ``_memory_counts`` make."""

    class _Session:
        def __init__(self, rows: list[Any], count_row: tuple[Any, ...]) -> None:
            self.queries: list[str] = []
            self._rows = rows
            self._count_row = count_row

        async def execute(self, stmt: Any) -> Any:
            self.queries.append(str(stmt))

            class _Result:
                def __init__(self, rows: list[Any]) -> None:
                    self._rows = rows

                def scalars(self) -> Any:
                    return self

                def all(self) -> list[Any]:
                    return self._rows

                def first(self) -> Any:
                    return self._count_row

                def scalar_one_or_none(self) -> Any:
                    return None

            return _Result(self._rows)

    return _Session(rows or [], count_row)


def _sync_row(source: str, *, synced: bool = True) -> SimpleNamespace:
    """A ``sync_state`` stand-in: everything ``health_from_rows`` reads."""
    return SimpleNamespace(
        source=source,
        last_run_at=datetime.now(UTC).replace(microsecond=0) if synced else None,
        last_status="success" if synced else None,
        last_error=None,
    )


def _reader(
    token: str | None = None,
    scope: str | None = None,
    source: str = "broker",
    error: str | None = None,
):
    """A token reader returning a canned answer shaped like ``OwnerToken``."""

    def _read(settings: Any = None, **_: Any) -> Any:
        _ = settings
        return SimpleNamespace(
            token=token,
            scope=scope,
            source=source,
            error=error,
            expires_at=None,
            refreshed=False,
            refresh_persisted=None,
        )

    return _read


def _rail_url(html: str, rail: str) -> str:
    """The displayed endpoint of *rail*'s row, as the page shows it."""
    import re

    match = re.search(r'data-rail="' + rail + r'"', html)
    assert match, rail
    window = html[match.start() : match.start() + 1600]
    shown = re.search(r"data-rail-url[^>]*>\s*([^<]+)", window)
    assert shown, rail
    return shown.group(1).strip()


def _boom(settings: Any = None, **_: Any) -> Any:
    """A token reader that fails the way a genuine outage does."""
    _ = settings
    raise RuntimeError("broker socket dropped")


async def _raise_execute(_stmt: Any) -> Any:
    """A session whose one read fails."""
    raise RuntimeError("connection reset")


# ---------------------------------------------------------------------------
# The page, and the sections the header links to
# ---------------------------------------------------------------------------


class TestThePage:
    def test_the_five_section_anchors_are_on_the_page(self) -> None:
        html = _get(_make_app())
        for anchor in ("models", "ingest", "spotify", "memory", "appearance"):
            assert f'id="{anchor}"' in html, anchor

    def test_the_five_section_testids_are_on_the_page(self) -> None:
        html = _get(_make_app())
        for slug in ("llm", "ingest", "spotify", "memory", "theme"):
            assert f'data-testid="settings-{slug}"' in html, slug

    def test_the_five_sections_have_their_headings(self) -> None:
        html = _get(_make_app())
        for heading in (
            "Language model rails",
            "Ingest &amp; sync",
            "Spotify connection",
            "Memory &amp; retention",
            "Appearance",
        ):
            assert heading in html, heading

    def test_the_subnav_links_every_section(self) -> None:
        html = _get(_make_app())
        subnav = html.split('data-testid="settings-subnav"', 1)[1].split("</nav>", 1)[0]
        for anchor in ("models", "ingest", "spotify", "memory", "appearance"):
            assert f'href="#{anchor}"' in subnav, anchor

    def test_an_unreachable_database_degrades_without_a_500(self) -> None:
        html = _get(_make_app(_session(), db_available=False))
        assert "Database unavailable" in html
        assert "Ingest health is unavailable" in html


# ---------------------------------------------------------------------------
# 1 · LLM rails — unchecked until a button is pressed
# ---------------------------------------------------------------------------


class TestTheLLMRails:
    def test_the_three_chat_rails_render_with_their_controls(self) -> None:
        html = _get(_make_app())
        for rail in ("litellm", "opencode_go", "9router"):
            assert f'data-rail="{rail}"' in html, rail
            assert f'data-testid="settings-test-{rail}"' in html, "Test button"
            assert f'data-testid="settings-use-{rail}"' in html, "Use button"

    def test_each_rail_states_its_model_and_endpoint(self) -> None:
        """Each rail's model and endpoint are the *registry's*, not literals
        pinned in the test — the registry moves (S4 moved LiteLLM's gateway):
        the page that stopped showing what the config says would be the bug."""
        from spotify_ai.ai.runtime_llm import PROVIDERS

        html = _get(_make_app())
        for rail in ("litellm", "opencode_go", "9router"):
            spec = PROVIDERS[rail]
            assert spec["default_model"] in html, (rail, "model")
            # the page shows the endpoint a probe of this rail would use — the
            # same resolution the health route makes, so Test cannot disagree
            # with what was displayed.  The exact value moves with the
            # environment (S4 moved the gateway), so only its shape is pinned.
            shown = _rail_url(html, rail)
            assert shown.startswith(("http://", "https://")), (rail, shown)

    def test_rails_never_claim_a_probe_nobody_ran(self) -> None:
        html = _get(_make_app())
        assert "not checked yet" in html
        assert "reachable" not in html

    def test_no_selection_means_no_rail_claims_to_be_in_use(
        self, monkeypatch: Any
    ) -> None:
        import spotify_ai.ai.runtime_llm as runtime_llm

        monkeypatch.setattr(runtime_llm, "get_selection", lambda settings: None)
        html = _get(_make_app())
        rails = html.split('data-testid="settings-rails"', 1)[1].split("</section>", 1)[
            0
        ]
        assert "in use" not in rails

    def test_the_persisted_selection_is_named_on_its_rail(
        self, monkeypatch: Any
    ) -> None:
        import spotify_ai.ai.runtime_llm as runtime_llm

        selection = runtime_llm.RuntimeSelection(
            provider="opencode_go",
            model="custom-model",
            base_url="https://example.test/v1",
            api_key=None,
        )
        monkeypatch.setattr(
            "spotify_ai.ai.runtime_llm.get_selection", lambda settings: selection
        )
        html = _get(_make_app())
        assert "custom-model" in html
        rail = html.split('data-rail="opencode_go"', 1)[1].split("</article>", 1)[0]
        assert "in use" in rail
        assert 'data-rail-active="true"' in rail

    def test_the_check_all_button_is_on_the_page(self) -> None:
        html = _get(_make_app())
        assert "data-settings-check-all" in html

    def test_the_rail_buttons_carry_the_provider_ids_and_no_onclick(self) -> None:
        html = _get(_make_app())
        for rail in ("litellm", "opencode_go", "9router"):
            assert f'data-settings-rail-test="{rail}"' in html, "Test hook"
            assert f'data-settings-rail-use="{rail}"' in html, "Use hook"
        assert "onclick" not in html

    def test_each_rail_carries_its_key_badge(self) -> None:
        import re

        html = _get(_make_app())
        for rail in ("litellm", "opencode_go", "9router"):
            match = re.search(
                r'data-testid="rail-key-' + rail + r'"[^>]*>([^<]*)<', html
            )
            assert match, rail
            assert match.group(1) in ("key present", "no key"), (rail, match.group(1))


# ---------------------------------------------------------------------------
# 2 · Ingest & sync — the guarded Sync now
# ---------------------------------------------------------------------------


class TestTheIngestSection:
    def test_sync_now_posts_the_guarded_route_into_the_panel(self) -> None:
        html = _get(_make_app())
        assert 'hx-post="/ingest-health/sync-now"' in html
        assert 'hx-target="#ingest-health-panel"' in html

    def test_synced_and_never_synced_categories_say_so(self) -> None:
        fresh = _get(_make_app(_session([_sync_row("recently_played")])))
        assert 'data-testid="ingest-fresh-recently_played"' in fresh
        never = _get(_make_app(_session([_sync_row("recently_played", synced=False)])))
        assert 'data-testid="ingest-stale-recently_played"' in never
        assert "never synced" in never

    def test_no_rows_assess_every_category_as_never_synced(self) -> None:
        """No ``sync_state`` row is not "nothing registered": G-7 assesses every
        known category and comes back stale, which is the truer answer."""
        html = _get(_make_app(_session([])))
        assert "never synced" in html

    def test_an_unreadable_table_is_not_an_empty_table(self) -> None:
        session = _session()
        session.execute = _raise_execute
        html = _get(_make_app(session))
        assert "Ingest health is unavailable while the database cannot be read" in html

    def test_the_job_history_is_one_link_away(self) -> None:
        html = _get(_make_app())
        assert 'href="/jobs"' in html


# ---------------------------------------------------------------------------
# 3 · Spotify connection — the broker's answer, minus the token
# ---------------------------------------------------------------------------


class TestTheSpotifySection:
    def test_a_token_that_exists_says_connected(self) -> None:
        html = _get(_make_app(token_reader=_reader(token=SECRET, scope=GRANTED_SCOPE)))
        assert "connected" in html

    def test_the_token_value_is_never_rendered(self) -> None:
        html = _get(_make_app(token_reader=_reader(token=SECRET, scope=GRANTED_SCOPE)))
        assert SECRET not in html

    def test_full_coverage_admits_no_missing_scope(self) -> None:
        html = _get(_make_app(token_reader=_reader(token=SECRET, scope=GRANTED_SCOPE)))
        assert "not on the token" not in html

    def test_a_missing_scope_is_named_with_its_capability(self) -> None:
        narrow = " ".join(list(REQUIRED_SCOPES)[:1])
        html = _get(_make_app(token_reader=_reader(token=SECRET, scope=narrow)))
        assert "not on the token" in html
        assert "<code>" in html

    def test_no_token_is_its_own_state_with_the_reader_s_words(self) -> None:
        html = _get(
            _make_app(
                token_reader=_reader(token=None, error="the broker answered empty")
            )
        )
        assert "no token" in html
        assert "the broker answered empty" in html
        assert "not measured" in html

    def test_a_failed_read_is_not_confused_with_no_token(self) -> None:
        html = _get(_make_app(token_reader=_boom))
        assert "could not read" in html
        assert "not measured" in html


# ---------------------------------------------------------------------------
# 4 · Memory & retention — facts, not switches
# ---------------------------------------------------------------------------


def _memory_section(html: str) -> str:
    start = html.index('data-testid="settings-memory"')
    return html[start : html.index('data-testid="settings-theme"')]


class TestMemoryAndRetention:
    def test_the_windows_are_stated_with_their_one_source(self) -> None:
        html = _get(_make_app())
        assert "spotify_ai.services.data_lifecycle.RETENTION" in html
        assert "365 days" in html
        assert "90 days" in html
        assert "30 days" in html

    def test_the_audit_window_is_kept_forever_not_zeroed(self) -> None:
        html = _get(_make_app())
        assert "kept forever" in html

    def test_the_section_says_it_cannot_change_the_windows(self) -> None:
        html = _get(_make_app())
        assert "read-only" in html
        assert "no switch" in html

    def test_there_is_no_fake_toggle_in_the_memory_section(self) -> None:
        html = _get(_make_app())
        section = _memory_section(html)
        assert 'type="checkbox"' not in section
        assert 'role="switch"' not in section
        assert 'type="range"' not in section

    def test_the_store_s_totals_are_stated_from_one_place(self) -> None:
        html = _get(_make_app())
        assert 'data-testid="memory-counts"' in html
        assert "What is stored right now:" in html or "could not be read" in html

    def test_retirement_points_at_the_page_that_can_do_it(self) -> None:
        html = _get(_make_app())
        assert 'href="/memory"' in _memory_section(html)


# ---------------------------------------------------------------------------
# 5 · Theme — three states, the one in force marked
# ---------------------------------------------------------------------------


def _choice(html: str, value: str) -> str:
    tail = html.split(f'data-testid="theme-choice-{value}"', 1)[1]
    return tail.split("</a>", 1)[0]


def _theme_section(html: str) -> str:
    return html.split('data-testid="settings-theme"', 1)[1]


class TestTheThemeSection:
    def test_nothing_stored_means_auto_is_current(self) -> None:
        html = _get(_make_app())
        current = _theme_section(html)
        assert 'aria-current="true"' in _choice(current, "auto")
        assert "Currently <strong>auto</strong>" in current

    def test_a_stored_choice_is_respected(self) -> None:
        client = _make_app()
        client.cookies.set("spotify_theme", "dark")
        html = _get(client)
        assert 'aria-current="true"' in _choice(_theme_section(html), "dark")
        assert "Currently <strong>dark</strong>" in html

    def test_an_explicit_query_beats_the_stored_cookie(self) -> None:
        client = _make_app()
        client.cookies.set("spotify_theme", "dark")
        html = _get(client, "/settings?theme=light")
        assert "Currently <strong>light</strong>" in html
