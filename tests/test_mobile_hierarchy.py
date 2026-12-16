"""TASK-006 · mobile chat and dashboard hierarchy contracts.

Static checks for the mobile density pass plus rendered partial checks for the
"Show all" ranked-list expanders that keep the dashboard readable at 380/390px
without dropping rows from the DOM or changing desktop behaviour.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

WEB = Path(__file__).resolve().parents[1] / "src" / "spotify_ai" / "web"
CHAT_CSS = (WEB / "static" / "css" / "chat.css").read_text(encoding="utf-8")
DASHBOARD_CSS = (WEB / "static" / "css" / "dashboard.css").read_text(encoding="utf-8")
DASHBOARD_HTML = (WEB / "templates" / "dashboard.html").read_text(encoding="utf-8")
TOP_ARTISTS = (WEB / "templates" / "partials" / "_top_artists.html").read_text(
    encoding="utf-8"
)
TOP_TRACKS = (WEB / "templates" / "partials" / "_top_tracks.html").read_text(
    encoding="utf-8"
)
GENRES = (WEB / "templates" / "partials" / "_genres.html").read_text(encoding="utf-8")


class TestMobileChatHierarchy:
    def test_suggestions_become_a_2x2_grid_on_phones(self) -> None:
        mobile = CHAT_CSS[CHAT_CSS.index("TASK-006") :]
        assert "display: grid;" in mobile
        assert "grid-template-columns: repeat(2, minmax(0, 1fr));" in mobile
        assert "white-space: normal;" in mobile
        assert "-webkit-line-clamp: 3;" in mobile

    def test_primary_chat_touch_targets_meet_tap_min(self) -> None:
        mobile = CHAT_CSS[CHAT_CSS.index("TASK-006") :]
        assert "width: var(--tap-min);" in mobile
        assert "height: var(--tap-min);" in mobile
        assert 'body[data-chat-page="true"] .chat-followup-chip' in mobile
        assert 'body[data-chat-page="true"] .chat-suggestions-refresh' in mobile

    def test_rail_actions_are_subordinate_on_phones(self) -> None:
        mobile = CHAT_CSS[CHAT_CSS.index("TASK-006") :]
        assert ".chat-tool-btn.chat-clear-btn" in mobile
        assert "border-color: transparent;" in mobile
        assert "color: var(--color-text-secondary);" in mobile


class TestDashboardMobileHierarchy:
    def test_partials_render_expanders_with_accessible_controls(self) -> None:
        assert 'id="top-artists-list"' in TOP_ARTISTS
        assert 'data-ranked-toggle="top-artists-list"' in TOP_ARTISTS
        assert 'aria-controls="top-artists-list"' in TOP_ARTISTS
        assert 'id="top-tracks-list"' in TOP_TRACKS
        assert 'data-ranked-toggle="top-tracks-list"' in TOP_TRACKS
        assert 'id="genre-list"' in GENRES
        assert 'data-ranked-toggle="genre-list"' in GENRES
        for template in (TOP_ARTISTS, TOP_TRACKS, GENRES):
            assert 'aria-expanded="false"' in template
            assert "data-more-label=" in template
            assert "data-less-label=" in template

    def test_dashboard_script_toggles_expanded_state_and_labels(self) -> None:
        assert "data-ranked-toggle" in DASHBOARD_HTML
        assert "classList.toggle('is-expanded')" in DASHBOARD_HTML
        assert "setAttribute('aria-expanded'" in DASHBOARD_HTML
        assert "data-more-label" in DASHBOARD_HTML
        assert "data-less-label" in DASHBOARD_HTML

    def test_mobile_css_collapses_to_top_five_with_tap_sized_expander(self) -> None:
        assert ".ranked-more-btn" in DASHBOARD_CSS
        assert "min-height: var(--tap-min);" in DASHBOARD_CSS
        assert ".ranked-item:nth-child(n+6)" in DASHBOARD_CSS
        assert ".genre-item:nth-child(n+6)" in DASHBOARD_CSS
        assert ".is-expanded" in DASHBOARD_CSS


class TestRenderedExpanders:
    @staticmethod
    def _rows(count: int, kind: str) -> list[SimpleNamespace]:
        if kind == "artists":
            return [
                SimpleNamespace(
                    artist_id=i + 1,
                    name=f"Artist {i + 1}",
                    plays=100 - i,
                    hours=10.0 - i,
                    genre_hint="Rock, Indie",
                )
                for i in range(count)
            ]
        if kind == "tracks":
            return [
                SimpleNamespace(
                    track_id=i + 1,
                    name=f"Track {i + 1}",
                    artist_name=f"Artist {i + 1}",
                    plays=100 - i,
                    hours=10.0 - i,
                    uri=f"spotify:track:t{i + 1}",
                    spotify_uri=f"spotify:track:t{i + 1}",
                    spotify_id=f"t{i + 1}",
                )
                for i in range(count)
            ]
        return [
            SimpleNamespace(genre=f"Genre {i + 1}", plays=100 - i, percentage=10.0)
            for i in range(count)
        ]

    def test_rendered_lists_keep_rows_and_add_expander(self) -> None:
        from spotify_ai.web.pages import _jinja_env

        artists = self._rows(7, "artists")
        tracks = self._rows(6, "tracks")
        genres = self._rows(8, "genres")
        html_a = _jinja_env.get_template("partials/_top_artists.html").render(
            artists=artists, period_days=30, period_label="30 days"
        )
        html_t = _jinja_env.get_template("partials/_top_tracks.html").render(
            tracks=tracks, period_days=30, period_label="30 days"
        )
        html_g = _jinja_env.get_template("partials/_genres.html").render(
            genres=genres, period_days=30, period_label="30 days"
        )
        # All rows stay in the DOM; mobile CSS reveals them on expand.
        assert html_a.count('class="ranked-item"') == 7
        assert html_t.count('class="ranked-item"') == 6
        assert html_g.count('class="genre-item"') == 8
        assert 'data-ranked-toggle="top-artists-list"' in html_a
        assert "Show all 7 artists" in html_a
        assert 'data-ranked-toggle="top-tracks-list"' in html_t
        assert "Show all 6 tracks" in html_t
        assert 'data-ranked-toggle="genre-list"' in html_g
        assert "Show all 8 genres" in html_g
