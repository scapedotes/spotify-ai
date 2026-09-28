"""Tests for the cost-ladder decision record and its probe (roadmap H-6).

`docs/cost-ladder.md` is a *dated measurement log*, so its numbers are deliberately not
gated against the database — a document that asserts "271,629 plays" on every run goes red
the next time the owner listens to a song, which is the failure mode the doc-freshness
registry exists to avoid (see the doc's own closing note).  What is gated here is
everything a decision record must not lose in an edit:

* the three rungs, and inside each one: a measured p95, a monthly price with the date it
  was read, the ops burden, the lock-in surface and the one command that leaves the rung;
* the default rung and the numeric triggers that move the decision;
* the single total monthly figure, and A-13's min-instances decision with its own line;
* an explicit "not measured" list, so a later edit cannot quietly promote a projection to
  a measurement;
* every in-document anchor and every relative link resolves.

The probe's statistics and its loopback guard are asserted offline; no connection is made.
"""

import importlib.util
import re
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine

REPO = Path(__file__).resolve().parents[1]
DOC_PATH = REPO / "docs" / "cost-ladder.md"
SCRIPT_PATH = REPO / "scripts" / "measure_cost_ladder.py"

_spec = importlib.util.spec_from_file_location("measure_cost_ladder", SCRIPT_PATH)
assert _spec is not None and _spec.loader is not None, f"cannot load {SCRIPT_PATH}"
probe = importlib.util.module_from_spec(_spec)
sys.modules["measure_cost_ladder"] = probe
_spec.loader.exec_module(probe)

DOC = DOC_PATH.read_text()
RUNGS = ("in place", "serverless managed", "self-hosted small VM")


def section(heading: str) -> str:
    """The text of the ``## <heading>`` section, up to the next ``## ``."""
    match = re.search(rf"^## {re.escape(heading)}.*?$", DOC, re.MULTILINE)
    assert match is not None, f"docs/cost-ladder.md has no '## {heading}' section"
    rest = DOC[match.end() :]
    end = re.search(r"^## ", rest, re.MULTILINE)
    return rest[: end.start()] if end else rest


def rung_section(number: int) -> str:
    """The rung's section, whichever of the three titles it carries."""
    match = re.search(rf"^## Rung {number} — (?P<title>.+)$", DOC, re.MULTILINE)
    assert match is not None, (
        f"docs/cost-ladder.md has no '## Rung {number} — …' heading"
    )
    return section(f"Rung {number} — {match.group('title')}")


# ── the document ─────────────────────────────────────────────────────────────


def test_document_exists_and_states_it_is_a_decision():
    assert DOC_PATH.is_file()
    assert "cost ladder" in DOC.lower()
    assert "decision" in DOC.lower()


@pytest.mark.parametrize("number", (1, 2, 3))
def test_every_rung_carries_the_required_fields(number: int):
    body = rung_section(number)
    assert re.search(r"\*\*Measured p95", body), f"rung {number} names no measured p95"
    assert "**Monthly price" in body, f"rung {number} names no monthly price"
    assert "**Ops burden" in body, f"rung {number} names no ops burden"
    assert "**Lock-in surface" in body, f"rung {number} names no lock-in surface"
    assert "one command" in body, f"rung {number} names no exit command"
    assert "2026-09-28" in body or "2026-09-26" in body, (
        f"rung {number} gives a price with no date it was read"
    )


def test_every_rung_has_a_distinct_title():
    titles = re.findall(r"^## Rung (\d) — (.+)$", DOC, re.MULTILINE)
    assert [t[0] for t in titles] == ["1", "2", "3"]
    assert len({t[1] for t in titles}) == 3
    for _, title in titles:
        assert any(word in title for word in RUNGS)


def test_the_default_rung_is_stated_with_numeric_triggers():
    assert "**The default is rung 1**" in DOC
    triggers = section("The answer, in one screen")
    assert "**The triggers that move the decision**" in triggers
    assert "$20" in triggers and "$25" in triggers
    assert re.search(r"breaches E-9's 200 ms budget", triggers)


def test_the_total_is_a_single_number():
    assert "**Total monthly figure, as one number" in DOC
    total = section("The total, itemised")
    assert "**≈ $14/month**" in total
    assert "≈ $34/month" in total


def test_a_13_decision_and_monthly_line_are_carried_here():
    body = section("A-13's decision and its monthly line")
    assert "minScale=0` stays" in body
    assert "≈ $26" in body and "≈ $105" in body and "≈ $10" in body
    assert "≈ $25/month" in body
    assert "A-13" in body


def test_measurements_are_separated_from_projections():
    assert section("Rung 2 — serverless managed Postgres (Neon)").count("not measured")
    summary = section("What is measured, what is not, and what would settle it")
    assert "**measured**" in summary
    # the fixture-vs-live gap is admitted in its own subsection, not buried
    assert "the one place it is not met" in DOC
    assert "same fixture" in DOC


def test_the_price_sources_carry_their_read_dates():
    assert DOC.count("2026-09-28") >= 5
    assert "Cloud SQL pricing page" in DOC
    assert "Neon's pricing page" in DOC
    assert "2026-09-26" in DOC, "in-repo figures must cite the documents they came from"


def test_the_probe_is_named_as_the_instrument_and_h2_as_its_successor():
    assert "scripts/measure_cost_ladder.py" in DOC
    assert "**H-2**" in DOC and "scripts/bench_db.py" in DOC


def test_relative_links_resolve():
    for target in re.findall(r"\]\(([a-zA-Z0-9_./-]+\.md)\)", DOC):
        resolved = (DOC_PATH.parent / target).resolve()
        assert resolved.is_file(), f"docs/cost-ladder.md links to missing {target}"


def test_internal_anchors_resolve():
    headings = re.findall(r"^#{1,6} (.+)$", DOC, re.MULTILINE)

    def slug(text: str) -> str:
        lowered = text.strip().lower()
        return re.sub(r"[^a-z0-9 -]", "", lowered).replace(" ", "-")

    available = {slug(h) for h in headings}
    anchors = set(re.findall(r"\]\(#([a-z0-9-]+)\)", DOC))
    assert anchors, "the document links to nothing internally"
    assert anchors <= available, f"broken anchors: {sorted(anchors - available)}"


# ── the probe ────────────────────────────────────────────────────────────────


def test_percentile_is_nearest_rank_and_never_invents_a_value():
    sample = [float(value) for value in range(1, 21)]  # 1..20
    assert probe.percentile(sample, 0.50) in sample
    assert probe.percentile(sample, 0.50) == 10.0
    assert probe.percentile(sample, 0.95) == 19.0
    assert probe.percentile(sample, 1.0) == 20.0
    assert probe.percentile([3.0], 0.5) == 3.0


def test_percentile_refuses_an_empty_sample():
    with pytest.raises(ValueError):
        probe.percentile([], 0.95)


def test_the_query_set_is_the_apps_own_sql():
    statements = probe.query_set()
    assert len(statements) == 11
    assert len(set(statements)) == 11
    for name, (statement, _params) in statements.items():
        assert name.strip()
        assert "SELECT" in str(statement).upper(), f"{name} is not a query"


def test_the_scale_loader_refuses_a_non_loopback_target():
    remote = create_engine("postgresql+psycopg2://u:p@db.example.com:5432/spotify")
    counts = {"artists": 1, "tracks": 1, "listening_history": 1}
    with pytest.raises(SystemExit, match="non-loopback"):
        probe.load_scale(remote, counts)
    with pytest.raises(SystemExit, match="non-loopback"):
        probe.clear_scale(remote)


def test_loopback_detection_matches_the_guard_it_claims():
    assert probe._loopback(create_engine("postgresql://u:p@127.0.0.1:5433/spotify"))
    assert probe._loopback(create_engine("postgresql://u:p@localhost:5433/spotify"))
    assert not probe._loopback(create_engine("postgresql://u:p@10.21.0.3:5432/spotify"))


def test_the_measured_statements_cover_every_surface_the_doc_names():
    names = set(probe.query_set())
    for surface in ("home:", "insights:", "explore:"):
        assert any(name.startswith(surface) for name in names), surface
    assert any("HNSW" in name for name in names), (
        "the vector search is not in the query set"
    )
