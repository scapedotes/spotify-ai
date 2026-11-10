"""S2 · a play row states its platform and source, not the columns' raw text.

The ``platform`` column holds Spotify's ``product;reason;version`` triple and
``source`` holds the ingest source, whose seeded value is literally ``fixture``.
The history rows printed both verbatim, so the page showed
``Partner Spotify Web Player;;1.0.0`` and ``fixture`` — the same class of
unformatted concatenation the redesign was asked to remove.  These are the two
formatters the template now uses, measured directly.
"""

from __future__ import annotations

from spotify_ai.web.pages import platform_label, source_label


def test_an_empty_reason_segment_never_reaches_the_row() -> None:
    assert platform_label("Partner Spotify Web Player;;1.0.0") == (
        "Partner Spotify Web Player · 1.0.0"
    )


def test_a_repeated_product_name_is_not_printed_twice() -> None:
    # "Partner Android Auto;Android Auto;4.2" used to read with the product twice.
    assert platform_label("Partner Android Auto;Android Auto;4.2") == (
        "Partner Android Auto · 4.2"
    )


def test_a_platform_without_a_version_keeps_its_product_name() -> None:
    assert platform_label("Android OS") == "Android OS"
    assert platform_label("Partner Google cast_tv;Nest Hub") == (
        "Partner Google Cast TV"
    )


def test_a_machine_enum_is_not_printed_as_an_enum() -> None:
    # ``cast_tv`` is Spotify's machine name for the Cast product.
    assert platform_label("Partner Google cast_tv;Nest Hub;2.0") == (
        "Partner Google Cast TV · 2.0"
    )
    assert "_" not in platform_label("Partner Google cast_tv;Nest Hub;2.0")


def test_no_separator_run_survives_any_input() -> None:
    for raw in ("", None, ";;", "a;;", ";;b", "a; ;b"):
        assert ";;" not in platform_label(raw)


def test_the_fixture_source_reads_as_sample_data() -> None:
    assert source_label("fixture") == "sample data"
    assert source_label("Fixture") == "sample data"


def test_a_real_source_is_left_alone() -> None:
    assert source_label("spotify_api") == "spotify_api"
    assert source_label("") == ""
