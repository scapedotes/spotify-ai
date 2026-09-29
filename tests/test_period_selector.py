"""Tests for the one period selector (roadmap C-1).

These cover the module rules. The *wiring* rule - that no surface reads a period from its
own private default any more - is asserted by ``test_period_selector_wiring.py``, which
reads the page module itself.
"""

from __future__ import annotations

import pytest

from spotify_ai.services.period import (
    DEFAULT_PERIOD,
    PERIODS,
    Period,
    parse_period,
    resolve_period,
)

FIVE_SLUGS = ("7d", "30d", "90d", "1y", "all")
FIVE_DAYS = (7, 30, 90, 365, 3650)


class TestTheDeclaredSet:
    def test_there_are_exactly_five_periods(self) -> None:
        assert len(PERIODS) == 5

    def test_the_slugs_are_the_five_documented_ones_in_order(self) -> None:
        assert tuple(p.slug for p in PERIODS) == FIVE_SLUGS

    def test_the_day_counts_are_the_five_documented_ones_in_order(self) -> None:
        assert tuple(p.days for p in PERIODS) == FIVE_DAYS

    def test_slugs_are_unique(self) -> None:
        slugs = [p.slug for p in PERIODS]
        assert len(set(slugs)) == len(slugs)

    def test_day_counts_are_unique(self) -> None:
        days = [p.days for p in PERIODS]
        assert len(set(days)) == len(days)

    def test_a_slug_is_never_shadowed_by_a_day_count(self) -> None:
        # "30" must not collide with a slug, or ?period=30 and ?period=30d could disagree.
        assert not (set(FIVE_SLUGS) & {str(d) for d in FIVE_DAYS})

    def test_every_period_carries_a_human_label(self) -> None:
        for period in PERIODS:
            assert period.label.strip()

    def test_the_windows_are_ordered_shortest_first(self) -> None:
        assert [p.days for p in PERIODS] == sorted(p.days for p in PERIODS)

    def test_a_period_is_immutable(self) -> None:
        with pytest.raises(Exception):
            PERIODS[0].days = 1  # type: ignore[misc]


class TestResolution:
    @pytest.mark.parametrize(
        ("slug", "days"),
        [("7d", 7), ("30d", 30), ("90d", 90), ("1y", 365), ("all", 3650)],
    )
    def test_each_slug_resolves_to_its_day_count(self, slug: str, days: int) -> None:
        period, fell_back = parse_period(slug)
        assert (period.days, fell_back) == (days, False)

    @pytest.mark.parametrize("days", FIVE_DAYS)
    def test_each_day_count_resolves_back_to_itself(self, days: int) -> None:
        # An API caller sends days; the same value must resolve rather than fall back.
        period, fell_back = parse_period(days)
        assert (period.days, fell_back) == (days, False)

    def test_absent_is_the_default_and_is_not_a_fallback(self) -> None:
        assert parse_period(None) == (DEFAULT_PERIOD, False)

    def test_blank_is_the_default_and_is_not_a_fallback(self) -> None:
        assert parse_period("") == (DEFAULT_PERIOD, False)
        assert parse_period("   ") == (DEFAULT_PERIOD, False)

    def test_the_default_is_thirty_days(self) -> None:
        assert DEFAULT_PERIOD.days == 30

    @pytest.mark.parametrize("nonsense", ["banana", "0", "-30", "999999", "3.5", "%"])
    def test_an_unrecognised_value_falls_back_and_says_so(self, nonsense: str) -> None:
        period, fell_back = parse_period(nonsense)
        assert period is DEFAULT_PERIOD
        assert fell_back is True

    def test_case_and_whitespace_do_not_matter(self) -> None:
        assert resolve_period(" 90D ").days == 90

    def test_resolve_is_the_parse_result(self) -> None:
        assert resolve_period("1y") == parse_period("1y")[0]

    def test_resolution_never_raises(self) -> None:
        for raw in (None, "", " ", "x", 0, -1, 10**9, "\u0000"):
            assert isinstance(resolve_period(raw), Period)
