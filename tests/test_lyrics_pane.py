"""F-4 · the pane's render model, on its own.

Three of the roadmap's acceptance clauses are decided here, deliberately
without a database, an HTTP client or a clock:

* **"sync mode degrades to plain when no timed lyrics exist"** — the request is
  synced, the record has only a plain lyric, and the pane comes back in plain
  mode *with the reason stated* rather than empty or falsely timed;
* **"a missing lyric shows a stated empty state, not an error"** — every way a
  lyric can be absent (not cached, LRCLIB has none, rate-limited, the call
  failed, the track is instrumental, the cached answer has no words) produces a
  pane with a title and a reason, and none of them raises;
* **the cache's own record is what renders** — the provider, the id and
  ``fetched_at`` on the pane come from the :class:`LyricsRecord` and nowhere
  else, so the pane cannot invent a provenance.

The translation rules are here too, because "line for line or not at all" is a
decision and not a layout detail.
"""

from datetime import UTC, datetime
from typing import Any

import pytest

from spotify_ai.lyrics.pane import (
    DEGRADED_NO_SYNCED_REASON,
    EMPTY_ERROR_TITLE,
    EMPTY_INSTRUMENTAL_TITLE,
    EMPTY_NOT_CACHED_REASON,
    EMPTY_NOT_CACHED_TITLE,
    EMPTY_NOT_FOUND_TITLE,
    EMPTY_RATE_LIMITED_REASON,
    EMPTY_RATE_LIMITED_TITLE,
    EMPTY_UNUSABLE_TITLE,
    TRANSLATION_MISMATCH_REASON,
    TRANSLATION_MODE_REASON,
    LyricsMode,
    LyricsRecord,
    TranslationRecord,
    build_pane,
    normalize_mode,
    parse_synced,
    plain_lines,
)

FETCHED_AT = datetime(2026, 9, 29, 9, 30, tzinfo=UTC)
TRACK_ID = 11213

PLAIN = "Is this the real life?\nIs this just fantasy?\n"
SYNCED = "[ar:Queen]\n[offset:0]\n[00:12.00] Is this the real life?\n[00:17.12] Is this just fantasy?\n"


def _record(**overrides: Any) -> LyricsRecord:
    values: dict[str, Any] = {
        "track_id": TRACK_ID,
        "provider": "lrclib",
        "fetch_status": "found",
        "fetched_at": FETCHED_AT,
        "provider_id": "3396226",
        "match_kind": "exact",
        "plain_lyrics": PLAIN,
        "synced_lyrics": SYNCED,
    }
    values.update(overrides)
    return LyricsRecord(**values)


class TestParsing:
    """The provider sends LRC; these are the shapes it really contains."""

    def test_a_timed_line_carries_its_second_and_its_stamp(self) -> None:
        lines = parse_synced("[00:12.00] Is this the real life?\n")
        assert len(lines) == 1
        assert lines[0].seconds == 12.0
        assert lines[0].stamp == "[00:12.00]"
        assert lines[0].text == "Is this the real life?"
        assert lines[0].timed

    def test_one_line_at_two_points_becomes_two_lines(self) -> None:
        """The chorus arrives on time every time it is sung."""
        lines = parse_synced("[00:12.00][01:02.50] Chorus\n")
        assert [line.seconds for line in lines] == [12.0, 62.5]
        assert {line.text for line in lines} == {"Chorus"}

    def test_metadata_and_untimed_text_are_dropped(self) -> None:
        lines = parse_synced("[ar:Queen]\n[offset:0]\nplain words\n[00:01.00] real\n")
        assert [line.text for line in lines] == ["real"]

    def test_an_empty_synced_field_is_no_lines(self) -> None:
        assert parse_synced(None) == ()
        assert parse_synced("   ") == ()
        assert parse_synced("[ar:Queen]\n") == ()

    def test_a_plain_lyric_keeps_its_lines_and_drops_its_blanks(self) -> None:
        lines = plain_lines("one\n\n\ntwo\n")
        assert [line.text for line in lines] == ["one", "two"]
        assert all(not line.timed for line in lines)

    def test_the_millisecond_stamp_survives_the_round_trip(self) -> None:
        assert parse_synced("[00:17.12] x\n")[0].stamp == "[00:17.12]"


class TestModes:
    """Synced when possible, plain when asked — and never a false sync."""

    def test_synced_is_the_default_mode(self) -> None:
        assert normalize_mode(None) == LyricsMode.SYNCED
        assert normalize_mode("") == LyricsMode.SYNCED

    def test_the_mode_is_case_insensitive_and_garbage_is_ignored(self) -> None:
        assert normalize_mode("PLAIN") == LyricsMode.PLAIN
        assert normalize_mode(" lyrics ") == LyricsMode.SYNCED

    def test_a_timed_lyric_renders_timed(self) -> None:
        pane = build_pane(TRACK_ID, "synced", _record())
        assert pane.mode == LyricsMode.SYNCED
        assert pane.synced
        assert pane.line_count == 2
        assert [line.seconds for line in pane.lines] == [12.0, 17.12]
        assert not pane.degraded

    def test_a_plain_request_over_a_timed_lyric_drops_the_timestamps(self) -> None:
        pane = build_pane(TRACK_ID, "plain", _record())
        assert pane.mode == LyricsMode.PLAIN
        assert pane.line_count == 2
        assert all(line.seconds is None and line.stamp is None for line in pane.lines)
        assert not pane.degraded, "plain was asked for; nothing degraded"

    def test_sync_mode_degrades_to_plain_when_no_timed_lyric_exists(self) -> None:
        """The acceptance clause, verbatim."""
        pane = build_pane(TRACK_ID, "synced", _record(synced_lyrics=None))

        assert pane.mode == LyricsMode.PLAIN
        assert not pane.synced
        assert pane.degraded
        assert pane.degrade_reason == DEGRADED_NO_SYNCED_REASON
        assert pane.line_count == 2
        assert all(not line.timed for line in pane.lines)

    def test_a_synced_field_with_no_parseable_line_also_degrades(self) -> None:
        """A synced payload with no ``[mm:ss]`` is not a synced lyric."""
        pane = build_pane(TRACK_ID, "synced", _record(synced_lyrics="no tags here\n"))

        assert pane.mode == LyricsMode.PLAIN
        assert pane.degraded
        assert pane.line_count == 2


class TestTheStatedEmptyStates:
    """ "No lyric" is an answer, so it is rendered — never raised, never blank."""

    def test_nothing_cached_yet_says_so_and_offers_the_fetch(self) -> None:
        pane = build_pane(TRACK_ID, "synced", None)

        assert pane.empty
        assert pane.status == "not_cached"
        assert not pane.cached
        assert pane.empty_title == EMPTY_NOT_CACHED_TITLE
        assert pane.empty_reason == EMPTY_NOT_CACHED_REASON
        assert pane.provider is None

    def test_the_provider_having_no_lyric_is_not_an_error(self) -> None:
        pane = build_pane(
            TRACK_ID,
            "synced",
            _record(
                fetch_status="not_found",
                plain_lyrics=None,
                synced_lyrics=None,
                detail="HTTP 404 from LRCLIB",
            ),
        )

        assert pane.empty
        assert pane.status == "not_found"
        assert pane.empty_title == EMPTY_NOT_FOUND_TITLE
        assert pane.provider == "lrclib", "the answer is still the provider's"
        assert pane.fetched_at_label == "2026-09-29 09:30 UTC"

    def test_a_rate_limited_answer_states_its_retry_after(self) -> None:
        pane = build_pane(
            TRACK_ID,
            "synced",
            _record(
                fetch_status="rate_limited",
                plain_lyrics=None,
                synced_lyrics=None,
                retry_after_seconds=3600,
                detail="429 with Retry-After: 3600s",
            ),
        )

        assert pane.empty_title == EMPTY_RATE_LIMITED_TITLE
        assert pane.retry_after_seconds == 3600
        assert "3600 seconds" in pane.empty_reason
        assert pane.empty_reason.startswith(EMPTY_RATE_LIMITED_REASON)

    def test_a_failed_lookup_says_what_the_provider_said(self) -> None:
        pane = build_pane(
            TRACK_ID,
            "synced",
            _record(
                fetch_status="error",
                plain_lyrics=None,
                synced_lyrics=None,
                detail="ConnectError",
            ),
        )

        assert pane.empty_title == EMPTY_ERROR_TITLE
        assert "ConnectError" in pane.empty_reason

    def test_an_instrumental_track_is_stated_not_invented(self) -> None:
        pane = build_pane(
            TRACK_ID,
            "synced",
            _record(
                instrumental=True, plain_lyrics=None, synced_lyrics=None, detail=None
            ),
        )

        assert pane.empty_title == EMPTY_INSTRUMENTAL_TITLE
        assert "none are invented" in pane.empty_reason

    def test_an_answer_with_no_words_in_it_is_stated_as_such(self) -> None:
        pane = build_pane(
            TRACK_ID,
            "synced",
            _record(plain_lyrics=None, synced_lyrics=None, detail=None),
        )

        assert pane.empty_title == EMPTY_UNUSABLE_TITLE
        assert pane.status == "found", "the provider answered; it had no words"

    def test_every_empty_state_has_its_own_words(self) -> None:
        titles = {
            EMPTY_NOT_CACHED_TITLE,
            EMPTY_NOT_FOUND_TITLE,
            EMPTY_RATE_LIMITED_TITLE,
            EMPTY_ERROR_TITLE,
            EMPTY_INSTRUMENTAL_TITLE,
            EMPTY_UNUSABLE_TITLE,
        }
        assert len(titles) == 6
        assert all(title.strip() for title in titles)


class TestProvenance:
    """``provider`` and ``fetched_at`` come off the record, never off thin air."""

    def test_the_pane_carries_the_records_provider_and_time(self) -> None:
        pane = build_pane(TRACK_ID, "synced", _record())

        assert pane.provider == "lrclib"
        assert pane.provider_id == "3396226"
        assert pane.match_kind == "exact"
        assert pane.fetched_at == FETCHED_AT
        assert pane.fetched_at_label == "2026-09-29 09:30 UTC"

    def test_a_record_without_a_time_states_that_rather_than_inventing_one(
        self,
    ) -> None:
        pane = build_pane(TRACK_ID, "synced", _record(fetched_at=None))
        assert pane.fetched_at is None
        assert pane.fetched_at_label is None


class TestTranslations:
    """Line for line, in the same mode, or a stated refusal."""

    def _translation(self, **overrides: Any) -> TranslationRecord:
        values: dict[str, Any] = {
            "track_id": TRACK_ID,
            "lang": "de",
            "lines": ("Ist das das echte Leben?", "Ist das nur Fantasie?"),
            "provider": "llm:test-model",
            "mode": "synced",
            "created_at": FETCHED_AT,
        }
        values.update(overrides)
        return TranslationRecord(**values)

    def test_a_matching_translation_rides_on_each_line(self) -> None:
        pane = build_pane(TRACK_ID, "synced", _record(), self._translation())

        assert pane.translated
        assert pane.translation_lang == "de"
        assert pane.translation_provider == "llm:test-model"
        assert [line.translated for line in pane.lines] == [
            "Ist das das echte Leben?",
            "Ist das nur Fantasie?",
        ]
        assert pane.translation_reason is None

    def test_a_short_translation_is_refused_rather_than_misaligned(self) -> None:
        pane = build_pane(
            TRACK_ID, "synced", _record(), self._translation(lines=("nur eine",))
        )

        assert not pane.translated
        assert pane.translation_reason == TRANSLATION_MISMATCH_REASON
        assert [line.text for line in pane.lines][0].startswith("Is this")
        assert pane.translation_lang == "de", "it is named, not hidden"

    def test_a_translation_of_the_other_mode_is_refused(self) -> None:
        pane = build_pane(
            TRACK_ID, "synced", _record(), self._translation(mode="plain")
        )

        assert not pane.translated
        assert pane.translation_reason == TRANSLATION_MODE_REASON

    def test_an_empty_pane_ignores_a_translation(self) -> None:
        pane = build_pane(TRACK_ID, "synced", None, self._translation())
        assert pane.empty
        assert not pane.translated


def test_the_record_shape_is_the_cache_row_it_claims_to_be() -> None:
    """The pane's record and the ORM model must not drift apart."""
    from spotify_ai.db.models import TrackLyrics

    columns = {column.name for column in TrackLyrics.__table__.columns}
    for field in LyricsRecord.__dataclass_fields__:
        assert field in columns, f"{field} is not a column of lyrics.track_lyrics"


@pytest.mark.parametrize("mode", ["synced", "plain"])
def test_a_pane_always_has_a_title_or_lines_but_never_neither(mode: str) -> None:
    """The card is never blank: lines, or a stated state."""
    for record in (None, _record(), _record(synced_lyrics=None, plain_lyrics=None)):
        pane = build_pane(TRACK_ID, mode, record)
        assert pane.lines or (pane.empty_title and pane.empty_reason)
