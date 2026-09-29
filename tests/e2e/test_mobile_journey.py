"""A-12, "the full journey, recorded".

One test run covers three things:

* ``test_full_journey_390x844`` - a Playwright run on a 390x844 device
  profile that signs in, visits every page of the app, asks the chat a
  question, and FAILS on any console error, any failed subresource request,
  or any horizontal overflow.  Runs against ``APP_BASE_URL`` and skips
  cleanly when that env var is unset (the default suite ignores tests/e2e
  entirely, so nothing in a default run reaches this file anyway).
* ``test_harness_cleans_the_fixture_control`` - proves the harness is able
  to PASS a clean page: the negative control for the failing fixtures below.
* ``test_harness_catches_console_error`` /
  ``test_harness_catches_failed_subresource`` /
  ``test_harness_catches_horizontal_overflow`` - point the same harness at a
  deliberately broken page served by a local fixture server and prove each
  A-12 check FAILS.  These are the self-test: without them the journey could
  be a harness that silently passes everything.
"""

import os

import pytest

from tests.e2e import journey_harness
from tests.e2e.journey_harness import (
    APP_PAGES,
    BASE_URL_ENV,
    CHAT_QUESTION,
    MOBILE_VIEWPORT,
    run_journey,
    run_journey_against_fixture,
)


def _skip_without_base_url() -> str:
    """Return APP_BASE_URL, or skip the journey with a clear reason.

    The deployed-URL half of A-12 is owner-gated: the URL exists only when
    the environment names one, and its absence is a skip, not a failure.
    """
    base_url = (os.environ.get(BASE_URL_ENV) or "").strip()
    if not base_url:
        pytest.skip(
            f"{BASE_URL_ENV} is not configured: no deployed URL to run the "
            "journey against (set APP_BASE_URL to a deployable URL, and "
            "SESSION_PASSWORD if its A-1 session gate is enabled)"
        )
    return base_url


def _assert_device_profile(result: journey_harness.JourneyResult) -> None:
    """The artifact must show the run happened on the A-12 device profile."""
    assert result.viewport == MOBILE_VIEWPORT, (
        f"journey ran on {result.viewport}, expected {MOBILE_VIEWPORT}"
    )


#: Mobile defects this baseline found on its first honest run and that no
#: roadmap item has fixed yet.  They stay visible here - and in the artifact -
#: instead of being asserted away: a failure NOT on this list fails the
#: journey, and an entry is deleted the moment its defect is fixed.
#: Measured 2026-09-27 against the local app on the 390x844 profile.
#:
#: Empty since B-5 ("the mobile layout pass"): the four overflows this list
#: held (/chat 16 px, /explore 134 px, /compatibility 6 px, /system-status
#: 27 px) were layout bugs - a full-bleed chat column cancelling the desktop
#: padding at the phone breakpoint, an explore column sized by its widest row,
#: and `minmax(320px/340px, 1fr)` grids whose minimum exceeded the phone's
#: column - and all four are fixed in style.css / the page templates.  The
#: list stays so the next defect is recorded rather than asserted away.
KNOWN_MOBILE_DEFECTS: tuple[str, ...] = ()


def test_full_journey_390x844() -> None:
    """Sign in, visit every page, ask the chat; fail on the A-12 checks.

    The failure message names every page visited (from the artifact) plus
    the specific failures, so a red run is actionable at a glance.
    """
    base_url = _skip_without_base_url()
    password = (os.environ.get("SESSION_PASSWORD") or "").strip() or None

    result = run_journey(
        base_url=base_url,
        session_password=password,
        question=CHAT_QUESTION,
        artifact=True,
    )

    unexpected = [
        failure
        for failure in result.failures
        if not any(failure.startswith(known) for known in KNOWN_MOBILE_DEFECTS)
    ]
    assert not unexpected, (
        "The full journey, recorded (A-12), found mobile failures that are not "
        "on the known-defect list. "
        f"Pages visited: {[p.path for p in result.pages]}. "
        f"Unexpected: {unexpected}. "
        f"All failures: {result.failures}. "
        f"Signed in: {result.signed_in}. "
        f"Chat answered: {result.chat.answered if result.chat else None}. "
        f"Artifact: {journey_harness.artifact_path(base_url)}"
    )
    _assert_device_profile(result)
    # Every page of the app was reached and named in the artifact (the chat
    # page is visited twice: once in the tour, once for the round-trip).
    visited = [page.path for page in result.pages]
    assert set(APP_PAGES) <= set(visited), (
        f"journey did not visit every page: missing {set(APP_PAGES) - set(visited)}"
    )
    if password:
        assert result.signed_in, (
            "journey did not sign in (SESSION_PASSWORD was set but sign-in failed)"
        )
    else:
        # The A-1 gate is off on this target, so staying signed out is correct;
        # the run says so in its advisories instead of failing.
        assert any("no SESSION_PASSWORD" in note for note in result.advisories)


def test_harness_cleans_the_fixture_control() -> None:
    """The harness passes a clean page: the failing fixtures are not vacuous.

    Runs signed out against the loopback fixture, so the chat round-trip is
    skipped by design (no session gate on the fixture server) - the control
    exercises the page-visit checks, which are the ones under proof.
    """
    result = run_journey_against_fixture("clean")
    assert result.failures == [], (
        f"the clean control page tripped a check: {result.failures}"
    )
    _assert_device_profile(result)
    assert [page.path for page in result.pages] == ["/", "/broken"]


def test_harness_catches_console_error() -> None:
    """A page whose script throws an uncaught error must FAIL the harness."""
    result = run_journey_against_fixture("console-error")
    assert any("/broken" in f and "console errors" in f for f in result.failures), (
        f"the harness did not catch the console error: {result.failures}"
    )


def test_harness_catches_failed_subresource() -> None:
    """A 404'd <script src> must FAIL the harness as a failed subresource."""
    result = run_journey_against_fixture("failed-subresource")
    assert any(
        "/broken" in f and "failed subresources" in f for f in result.failures
    ), f"the harness did not catch the failed subresource: {result.failures}"


def test_harness_catches_horizontal_overflow() -> None:
    """A 600 px element on a 390 px viewport must FAIL the harness."""
    result = run_journey_against_fixture("overflow")
    assert any(
        "/broken" in f and "horizontal overflow" in f for f in result.failures
    ), f"the harness did not catch the horizontal overflow: {result.failures}"
