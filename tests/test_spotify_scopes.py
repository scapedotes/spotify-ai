"""A-11 · the eleven scopes, the report, and what a missing one hides.

The roadmap row names the required set scope by scope and pins each one to the
item that needs it; this module holds that list still.  What is under test:

* :data:`REQUIRED_SCOPES` is *exactly* the eleven the roadmap names, in its
  order, and every one of them belongs to exactly one capability;
* a measurement is reported per scope **and** per capability, with the stated
  reason for every affordance it hides;
* "measured missing" and "not measured" are never conflated — the second hides
  an affordance but is not a claim that the token lacks a scope;
* extra scopes Spotify returns (the local PKCE flow asks for `user-top-read`)
  are ignored rather than counted;
* the plan degrade is explicit: while ``playlist-modify-*`` is absent D-9's write
  affordances are hidden and G-2 is blocked, and the one re-consent is reported
  as pending with the scopes it is missing.
"""

from datetime import UTC, datetime

import pytest

from spotify_ai.services import spotify_scopes

#: The roadmap's own list, transcribed from the A-11 row — deliberately written
#: out here rather than imported, so re-scoping the item has to change this test.
ROADMAP_SCOPES = (
    "user-read-private",
    "user-read-email",
    "user-read-playback-state",
    "user-read-currently-playing",
    "user-modify-playback-state",
    "user-library-modify",
    "user-follow-modify",
    "playlist-modify-public",
    "playlist-modify-private",
    "playlist-read-private",
    "playlist-read-collaborative",
)

#: What the broker's token carried when this item was implemented: the read
#: scopes the PKCE flow asks for, and none of the write or transport ones.
READ_ONLY_SCOPES = (
    "user-read-private",
    "user-read-email",
    "user-top-read",
    "user-read-recently-played",
    "user-read-playback-state",
    "user-read-currently-playing",
    "playlist-read-private",
    "playlist-read-collaborative",
)

WRITE_SCOPES = (
    "user-modify-playback-state",
    "user-library-modify",
    "user-follow-modify",
    "playlist-modify-public",
    "playlist-modify-private",
)

CHECKED_AT = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)


def _report(scope_value: object, source: str = spotify_scopes.BROKER_SOURCE):
    return spotify_scopes.build_report(
        scope_value, source=source, checked_at=CHECKED_AT
    )


def _scope_string(*scopes: str) -> str:
    return " ".join(scopes)


class TestTheRequiredSet:
    """The roadmap's eleven, and nothing re-scoped."""

    def test_required_scopes_are_the_roadmaps_eleven_in_its_order(self) -> None:
        assert spotify_scopes.REQUIRED_SCOPES == ROADMAP_SCOPES
        assert len(spotify_scopes.REQUIRED_SCOPES) == 11

    def test_no_scope_is_required_twice_and_each_belongs_to_one_capability(
        self,
    ) -> None:
        assert len(set(spotify_scopes.REQUIRED_SCOPES)) == 11
        assert set(spotify_scopes.SCOPE_CAPABILITY) == set(ROADMAP_SCOPES)
        assert len(spotify_scopes.SCOPE_CAPABILITY) == 11

    def test_every_capability_names_the_roadmap_item_it_serves(self) -> None:
        for capability in spotify_scopes.CAPABILITIES:
            assert capability.roadmap, capability.key
            assert capability.hidden_reason, capability.key
            assert capability.scopes, capability.key

    def test_the_reconsent_is_the_write_and_transport_set(self) -> None:
        assert set(spotify_scopes.RECONSENT_SCOPES) == set(WRITE_SCOPES)

    def test_the_capabilities_are_one_per_affordance(self) -> None:
        """Saving to the library and following an artist are two affordances.

        They are two *scopes* ``D-7`` asks for together, but a token can carry one
        and not the other (the owner's did), and hiding a working affordance
        because a different one is missing would be as wrong as showing a broken
        one.
        """
        assert set(spotify_scopes.CAPABILITY_BY_KEY) == {
            "profile",
            "now_playing",
            "transport",
            "library_write",
            "follow_write",
            "playlist_write",
            "playlist_read",
        }
        assert spotify_scopes.CAPABILITY_BY_KEY["library_write"].scopes == (
            "user-library-modify",
        )
        assert spotify_scopes.CAPABILITY_BY_KEY["follow_write"].scopes == (
            "user-follow-modify",
        )


class TestParsing:
    """A measurement, or the absence of one — never the two blurred."""

    def test_none_means_not_measured(self) -> None:
        assert spotify_scopes.parse_scopes(None) is None

    def test_an_empty_string_is_the_measurement_nothing_is_granted(self) -> None:
        assert spotify_scopes.parse_scopes("") == frozenset()

    def test_whitespace_and_commas_both_separate(self) -> None:
        assert spotify_scopes.parse_scopes("a b,c  d") == {"a", "b", "c", "d"}

    def test_a_sequence_is_accepted(self) -> None:
        assert spotify_scopes.parse_scopes(["a", " b ", ""]) == {"a", "b"}

    def test_a_non_string_is_not_a_measurement(self) -> None:
        assert spotify_scopes.parse_scopes(1234) is None


class TestTheReport:
    """Per-scope rows and per-capability verdicts."""

    def test_all_eleven_granted_enables_every_capability(self) -> None:
        report = _report(_scope_string(*ROADMAP_SCOPES))

        assert report.measured is True
        assert report.granted == frozenset(ROADMAP_SCOPES)
        assert report.missing == ()
        assert all(state.enabled for state in report.capabilities())
        assert all(state.state == "granted" for state in report.capabilities())
        assert all(state.reason is None for state in report.capabilities())

    def test_the_read_only_token_hides_the_write_capabilities_with_reasons(
        self,
    ) -> None:
        report = _report(_scope_string(*READ_ONLY_SCOPES))

        assert report.measured is True
        assert sorted(report.granted) == sorted(
            scope for scope in READ_ONLY_SCOPES if scope in ROADMAP_SCOPES
        )
        assert set(report.missing) == set(WRITE_SCOPES)

        for key in ("transport", "library_write", "playlist_write"):
            state = report.capability(key)
            assert state.enabled is False
            assert state.state == "hidden"
            assert state.measured is True
            assert state.reason is not None
            for scope in state.missing:
                assert scope in state.reason

    def test_the_read_capabilities_stay_live_on_the_same_token(self) -> None:
        report = _report(_scope_string(*READ_ONLY_SCOPES))

        assert report.grants("profile") is True
        assert report.grants("now_playing") is True
        assert report.grants("playlist_read") is True

    def test_an_unmeasured_token_hides_everything_and_says_so(self) -> None:
        report = _report(None, source=spotify_scopes.NO_SOURCE)

        assert report.measured is False
        assert report.granted == frozenset()
        assert set(report.missing) == set(ROADMAP_SCOPES)
        for state in report.capabilities():
            assert state.enabled is False
            assert state.state == "not_measured"
            assert state.reason == spotify_scopes.UNMEASURED_REASON
        assert report.grants("transport") is False

    def test_extra_scopes_are_not_counted_among_the_required(self) -> None:
        report = _report(_scope_string(*ROADMAP_SCOPES, "user-top-read", "streaming"))

        assert report.granted == frozenset(ROADMAP_SCOPES)
        assert "user-top-read" not in report.granted
        assert len(report.scope_rows()) == 11

    def test_scope_rows_are_one_per_required_scope_in_order(self) -> None:
        rows = _report(_scope_string(*READ_ONLY_SCOPES)).scope_rows()

        assert [row["scope"] for row in rows] == list(ROADMAP_SCOPES)
        assert all(row["capability_label"] for row in rows)
        assert {row["state"] for row in rows} == {"granted", "missing"}
        assert rows[0]["state"] == "granted"
        assert rows[4]["state"] == "missing"  # user-modify-playback-state

    def test_as_dict_is_json_safe_and_complete(self) -> None:
        payload = _report(_scope_string(*READ_ONLY_SCOPES)).as_dict()

        assert payload["measured"] is True
        assert payload["checked_at"] == CHECKED_AT.isoformat()
        assert len(payload["required_scopes"]) == 11
        assert len(payload["scope_rows"]) == 11
        assert len(payload["capabilities"]) == len(spotify_scopes.CAPABILITIES)
        assert payload["missing_scopes"] == list(WRITE_SCOPES)
        assert payload["probe"] is None


class TestThePlanDegrade:
    """A-11: refused or skipped re-consent degrades the plan explicitly."""

    def test_d9_hides_its_writes_and_g2_is_blocked_without_the_write_scopes(
        self,
    ) -> None:
        degrade = _report(_scope_string(*READ_ONLY_SCOPES)).degrade()

        assert degrade["d9_write_affordances"] == "hidden"
        assert degrade["g2_archive_automations"] == "blocked"
        assert degrade["items"]["D-9"]["state"] == "hidden"
        assert degrade["items"]["G-2"]["state"] == "blocked"
        assert "playlist-modify" in degrade["items"]["G-2"]["reason"]
        assert degrade["reconsent"]["state"] == "pending"
        assert set(degrade["reconsent"]["missing"]) == set(WRITE_SCOPES)
        assert "connect" in degrade["reconsent"]["action"]
        # exactly one item is *blocked*: everything else merely hides an affordance
        assert {
            item
            for item, entry in degrade["items"].items()
            if entry["state"] == "blocked"
        } == {"G-2"}

    def test_the_same_items_are_available_once_the_scopes_land(self) -> None:
        degrade = _report(_scope_string(*ROADMAP_SCOPES)).degrade()

        assert degrade["d9_write_affordances"] == "visible"
        assert degrade["g2_archive_automations"] == "available"
        assert degrade["items"]["D-9"]["state"] == "available"
        assert degrade["items"]["G-2"]["state"] == "available"
        assert degrade["reconsent"]["state"] == "granted"
        assert degrade["reconsent"]["missing"] == []

    def test_an_unmeasured_token_does_not_claim_the_scopes_are_missing(self) -> None:
        degrade = _report(None, source=spotify_scopes.NO_SOURCE).degrade()

        assert degrade["d9_write_affordances"] == "hidden"
        assert degrade["items"]["G-2"]["state"] == "blocked"
        assert degrade["items"]["G-2"]["reason"] == spotify_scopes.UNMEASURED_REASON
        assert degrade["reconsent"]["state"] == "unmeasured"

    def test_a_capability_that_is_not_required_cannot_be_asked_for(self) -> None:
        report = _report(_scope_string(*ROADMAP_SCOPES))

        with pytest.raises(KeyError):
            report.capability("teleportation")


class TestTheTokenTheOwnerActuallyHas:
    """The measured token, transcribed: ten of eleven, missing the follow scope.

    The A-11 machine check read the broker's stored token on 2026-09-28 and got
    exactly this — every write and transport scope granted except
    ``user-follow-modify``.  The report has to be fine-grained enough to say
    *which* affordance that hides: saving works, following does not.
    """

    BROKER_SCOPES = tuple(
        scope for scope in ROADMAP_SCOPES if scope != "user-follow-modify"
    )

    def test_only_the_follow_affordance_is_hidden(self) -> None:
        report = _report(_scope_string(*self.BROKER_SCOPES))

        assert report.measured is True
        assert report.missing == ("user-follow-modify",)
        assert report.grants("library_write") is True
        assert report.grants("follow_write") is False
        assert report.capability("follow_write").state == "hidden"
        reason = report.capability("follow_write").reason
        assert reason is not None
        assert "user-follow-modify" in reason
        assert "D-7" in reason
        assert report.grants("transport") is True
        assert report.grants("playlist_write") is True
        assert report.grants("playlist_read") is True
        assert report.grants("profile") is True

    def test_the_plan_is_not_blocked_but_the_one_gap_is_named(self) -> None:
        degrade = _report(_scope_string(*self.BROKER_SCOPES)).degrade()

        assert degrade["d9_write_affordances"] == "visible"
        assert degrade["g2_archive_automations"] == "available"
        assert degrade["reconsent"]["state"] == "pending"
        assert degrade["reconsent"]["missing"] == ["user-follow-modify"]
        assert degrade["items"]["D-7"]["state"] == "available"
