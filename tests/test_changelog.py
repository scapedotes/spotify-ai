"""I-15: the changelog must describe the image that is actually deployed.

In this project the deploy identity is the **image tag**, not a semver version:
``scripts/deploy.sh`` and ``deploy/gcp/cloudbuild.yaml`` tag the image with
``git rev-parse --short HEAD``, ``scripts/deploy.sh`` asserts that the running
revision's image carries the tag it just built, and ``smoke/test_deployed.py``
re-checks it against the live service.  ``docs/deployment-status.md`` records
which revision is current and which tag it runs.

A changelog that drifts from that is worse than no changelog — it is a confident
wrong statement about what shipped, which is the failure class (KI-001, KI-006,
KI-007) this roadmap exists to remove.  So these tests assert four things:

1. ``CHANGELOG.md`` parses into sections, newest first, with *Unreleased* first.
2. The newest **released** entry names the tag ``docs/deployment-status.md``
   records as the current deployed revision.
3. Every commit the file cites exists in this repository.
4. A section claiming a tag is *not in this history* is telling the truth — the
   excuse is checked, not believed.
5. When commit history itself is not consultable here (a shallow clone, or no git
   repository at all), the history-dependent checks skip with that reason instead
   of reporting every cited SHA as missing — a false failure, not drift.
"""

import pytest
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CHANGELOG = REPO / "CHANGELOG.md"
DEPLOYMENT_STATUS = REPO / "docs" / "deployment-status.md"

#: A section header: ``## app:<sha> — …`` or ``## Unreleased — …``.
SECTION = re.compile(r"^## (?P<title>.+?)\s*$", re.MULTILINE)
RELEASED_TAG = re.compile(r"^app:(?P<sha>[0-9a-f]{7,40})\b")
SHORT_SHA = re.compile(r"`(?P<sha>[0-9a-f]{7,40})`")
NOT_IN_HISTORY = "not in this history"

#: The first ``app:<sha>`` in the deployment record is the current revision; the
#: file says so in its own words ("**current**, image tag ``app:24e3d6e``").
DEPLOYED_TAG = re.compile(r"app:(?P<sha>[0-9a-f]{7,40})")


def _sections() -> list[tuple[str, str]]:
    """``(title, body)`` for every ``##`` section, in file order."""
    text = CHANGELOG.read_text()
    matches = list(SECTION.finditer(text))
    sections: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        sections.append((match.group("title").strip(), text[match.end() : end]))
    return sections


def _released(sections: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
    """``(tag, sha, body)`` for every released section, in file order."""
    released: list[tuple[str, str, str]] = []
    for title, body in sections:
        tag = RELEASED_TAG.match(title)
        if tag:
            released.append((title, tag.group("sha"), body))
    return released


def _git_commit_exists(sha: str) -> bool:
    result = subprocess.run(
        ["git", "cat-file", "-e", f"{sha}^{{commit}}"],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    return result.returncode == 0


def _git_commit_date(sha: str) -> int:
    out = subprocess.run(
        ["git", "show", "-s", "--format=%ct", sha],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    )
    return int(out.stdout.strip())


def _classify_history_probe(
    returncode: int, stdout: str, stderr: str
) -> tuple[bool, str]:
    """``(usable, reason)`` from a ``git rev-parse --is-shallow-repository`` probe.

    *usable* means commit history is fully consultable and the history-dependent
    checks must run strict. Otherwise the reason names why they skip instead of
    failing: a shallow clone holds no full object history, and a failed probe
    means git cannot answer for the checkout at all — either way the checks
    would report every cited SHA as missing, which is a false failure, not
    changelog drift.
    """
    if returncode != 0:
        detail = stderr.strip() or f"exit code {returncode}"
        return False, (
            "git commit history is not consultable here "
            f"(`git rev-parse --is-shallow-repository` failed: {detail})"
        )
    if stdout.strip() == "true":
        return False, (
            "shallow clone: commit history is incomplete, so commit-existence "
            "and commit-date checks would report false failures"
        )
    return True, ""


def _git_history_state() -> tuple[bool, str]:
    """``(usable, reason)``: is this checkout's commit history fully readable?"""
    probe = subprocess.run(
        ["git", "rev-parse", "--is-shallow-repository"],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    return _classify_history_probe(probe.returncode, probe.stdout, probe.stderr)


def test_the_changelog_exists_and_has_an_unreleased_section_first() -> None:
    assert CHANGELOG.is_file(), f"missing {CHANGELOG}"
    sections = _sections()
    assert sections, "CHANGELOG.md has no '##' sections"
    title, _ = sections[0]
    assert title.startswith("Unreleased"), (
        "the first section must be the work that has landed but is not deployed; "
        f"found {title!r}"
    )


def test_the_newest_released_entry_matches_the_deployed_image_tag() -> None:
    """The acceptance criterion: the changelog names what is running."""
    status = DEPLOYMENT_STATUS.read_text()
    deployed = DEPLOYED_TAG.search(status)
    assert deployed, (
        f"{DEPLOYMENT_STATUS} no longer records an 'app:<sha>' image tag — this "
        "test cannot tie the changelog to the deployment until it does"
    )
    released = _released(_sections())
    assert released, "no released ('## app:<sha>') section in CHANGELOG.md"
    title, sha, _ = released[0]
    assert sha == deployed.group("sha"), (
        f"the newest released changelog entry is {title!r} ({sha}) but "
        f"docs/deployment-status.md records app:{deployed.group('sha')} as the "
        "current revision"
    )


def test_every_cited_commit_exists_in_this_repository() -> None:
    usable, reason = _git_history_state()
    if not usable:
        pytest.skip(reason)
    missing: list[str] = []
    for title, body in _sections():
        for cited in SHORT_SHA.findall(body):
            if not _git_commit_exists(cited):
                missing.append(f"{title}: {cited}")
    assert missing == [], f"cited commits that do not exist: {missing}"


def test_a_not_in_history_claim_is_true() -> None:
    """An unresolvable tag may be listed — but only when the file says so."""
    usable, reason = _git_history_state()
    if not usable:
        pytest.skip(reason)
    wrong: list[str] = []
    for title, sha, body in _released(_sections()):
        exists = _git_commit_exists(sha)
        claims_absent = NOT_IN_HISTORY in f"{title}\n{body}"
        if exists and claims_absent:
            wrong.append(f"{title}: claims absent but {sha} resolves")
        if not exists and not claims_absent:
            wrong.append(
                f"{title}: {sha} does not resolve and the section does not say so"
            )
    assert wrong == [], wrong


def test_released_entries_are_newest_first() -> None:
    usable, reason = _git_history_state()
    if not usable:
        pytest.skip(reason)
    resolvable = [
        (sha, _git_commit_date(sha))
        for _, sha, _ in _released(_sections())
        if _git_commit_exists(sha)
    ]
    dates = [date for _, date in resolvable]
    assert dates == sorted(dates, reverse=True), (
        "released entries must be newest first; commit dates are "
        f"{list(zip([sha for sha, _ in resolvable], dates))}"
    )


def test_history_probe_classification() -> None:
    """The probe verdict, not git: the classifier decides skip vs strict."""
    usable, reason = _classify_history_probe(0, "false\n", "")
    assert usable, "a full repository must run the history checks strict"
    assert reason == ""

    usable, reason = _classify_history_probe(0, "true\n", "")
    assert not usable
    assert "shallow clone" in reason

    usable, reason = _classify_history_probe(
        128, "", "fatal: not a git repository (or any of the parent directories)"
    )
    assert not usable
    assert "not consultable" in reason


def test_git_history_state_reports_shallow_clone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A shallow probe yields the skip reason, whatever git answers elsewhere."""

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        assert cmd == ["git", "rev-parse", "--is-shallow-repository"]
        return subprocess.CompletedProcess(cmd, 0, "true\n", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    usable, reason = _git_history_state()
    assert not usable
    assert "shallow clone" in reason


def test_history_dependent_checks_skip_without_a_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No git repository here must skip the three history checks, never fail them."""

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(cmd, 128, "", "fatal: not a git repository")

    monkeypatch.setattr(subprocess, "run", fake_run)
    for check in (
        test_every_cited_commit_exists_in_this_repository,
        test_a_not_in_history_claim_is_true,
        test_released_entries_are_newest_first,
    ):
        with pytest.raises(pytest.skip.Exception):
            check()
