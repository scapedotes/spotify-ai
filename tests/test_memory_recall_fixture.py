"""The F-5 acceptance test: the recall fixture's score, printed and gated.

Roadmap row F-5: *"A fixture set of (question → memory that must be recalled)
scores ≥ 90 % hit@3, and the test prints the score; a regression below the bar
fails the suite."*

How the three halves of that are met here:

* **the fixture** is ``tests/fixtures/memory_recall_fixture.json`` — 28 memories
  and 33 questions, carrying real ``bge-base-en-v1.5`` vectors for both sides so
  the score does not depend on a model download at test time;
* **the score is printed** by :meth:`RecallReport.format_table` (run with ``-s``
  or pytest's ``-rA`` to see it, and it is printed again inside the assertion
  message when the bar is not met);
* **a regression fails the suite** through :func:`_require_bar`, which is what
  every measurement in this file is asserted with — and which
  ``TestTheBar`` proves *does* fail, both on a synthetic score and on a real
  single-lane measurement.

Isolation (as in ``tests/test_migrations.py``): the corpus is inserted into
``conversation_memory`` on the live Cloud SQL database inside a **transaction
that is always rolled back**, and the lanes read only the fixture's own session
id.  Nothing the evaluation writes survives, and no memory of the owner's is
read.  Without a reachable database the file skips and says so.
"""

import asyncio
import importlib.util
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import text

from spotify_ai.ai.memory.recall_eval import (
    DEFAULT_FIXTURE_PATH,
    HIT_AT_3_BAR,
    MODE_LANES,
    REPORT_KS,
    SHIPPED_MODE,
    RecallFixture,
    RecallReport,
    evaluate,
)

ROOT = Path(__file__).resolve().parent.parent
FIXTURE_PATH = ROOT / DEFAULT_FIXTURE_PATH

#: The fixture may grow; it may not be quietly shrunk after a regression, so the
#: committed corpus is held to a floor (the assertion is on the file, not on a
#: number in this docstring).
MIN_MEMORIES = 24
MIN_CASES = 30

#: One event loop for the whole module: ``async_engine`` pools connections bound
#: to the loop that opened them, so a per-test ``asyncio.run()`` either fails
#: with ``attached to a different loop`` or pays a fresh TLS+auth handshake
#: through the Cloud SQL proxy per test.  One loop avoids both.
_LOOP = asyncio.new_event_loop()


def _run(coro):
    """Run *coro* on the module's single event loop (see :data:`_LOOP`)."""
    return _LOOP.run_until_complete(coro)


def _require_bar(report: RecallReport) -> None:
    """Fail the test unless *report* clears the roadmap's bar.

    The printed table rides in the assertion message, so a red run shows the
    score and the misses rather than only that something changed.
    """
    rate = report.rate(SHIPPED_MODE, 3)
    assert rate >= HIT_AT_3_BAR, (
        f"{SHIPPED_MODE} hit@3 {rate:.1%} is below the {HIT_AT_3_BAR:.0%} bar\n"
        + report.format_table()
    )


@pytest.fixture
def live_engine():
    """The live async engine, skipping the test if the proxy/database is down."""
    from spotify_ai.db.session import async_engine

    async def probe() -> None:
        async with async_engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    try:
        _run(probe())
    except Exception as exc:  # noqa: BLE001 — any failure means "unreachable"
        pytest.skip(f"live database unreachable: {exc}")
    return async_engine


async def _score(engine, fixture: RecallFixture, modes=None) -> RecallReport:
    """Run one evaluation inside a transaction that is always rolled back."""
    conn = await engine.connect()
    trans = await conn.begin()
    try:
        return await evaluate(conn, fixture, modes=modes)
    finally:
        await trans.rollback()
        await conn.close()


class TestTheFixture:
    """The committed fixture is the corpus, not a placeholder."""

    def test_loads_and_is_internally_consistent(self):
        fixture = RecallFixture.load(FIXTURE_PATH)
        assert fixture.dim == 768
        assert fixture.embedder == "BAAI/bge-base-en-v1.5"
        assert len(fixture.memories) >= MIN_MEMORIES
        assert len(fixture.cases) >= MIN_CASES

    def test_every_case_names_a_memory_the_corpus_defines(self):
        fixture = RecallFixture.load(FIXTURE_PATH)
        keys = {memory.key for memory in fixture.memories}
        assert {case.expect for case in fixture.cases} <= keys
        # Every memory is a plausible answer to something, but only the ones the
        # cases name are scored; two memories sharing a key would be a copy-paste
        # bug rather than a corpus.
        assert len(keys) == len(fixture.memories)

    def test_vectors_are_real_and_the_right_size(self):
        raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        for entry in raw["memories"] + raw["cases"]:
            assert entry["vector_dims"] == raw["dim"]
        # A fixture whose vectors were all zeros would score perfectly on the
        # lexical lane alone and prove nothing about the vector lane.
        first = raw["memories"][0]["vector_b64"]
        assert len(set(first)) > 20

    def test_a_case_that_expects_an_unknown_memory_is_rejected(self):
        fixture = RecallFixture.load(FIXTURE_PATH)
        broken = replace(fixture, cases=[replace(fixture.cases[0], expect="m_nope")])
        with pytest.raises(ValueError, match="unknown memory"):
            broken.validate()


class TestRecallScore:
    """The roadmap's number, measured on the live lanes."""

    def test_the_fixture_scores_above_the_bar(self, live_engine):
        fixture = RecallFixture.load(FIXTURE_PATH)
        report = _run(_score(live_engine, fixture))
        print(report.format_table())  # noqa: T201 — the item asks for the score
        _require_bar(report)

    def test_the_hybrid_is_at_least_as_good_as_either_lane_alone(self, live_engine):
        # A fusion that loses to one of its inputs is not a fusion.  Measured
        # hit@3: hybrid 32/33, vector 32/33, lexical 29/33.
        fixture = RecallFixture.load(FIXTURE_PATH)
        report = _run(_score(live_engine, fixture))
        assert report.rate(SHIPPED_MODE, 3) >= report.rate("lexical", 3)
        assert report.rate(SHIPPED_MODE, 3) >= report.rate("vector", 3)

    def test_the_report_carries_both_ks_and_the_corpus_size(self, live_engine):
        fixture = RecallFixture.load(FIXTURE_PATH)
        report = _run(_score(live_engine, fixture))
        assert report.cases == len(fixture.cases)
        assert report.corpus == len(fixture.memories)
        assert set(REPORT_KS) <= set(report.hits[SHIPPED_MODE])


class TestTheBar:
    """A score below the bar must fail, not be reported."""

    def test_a_synthetic_regression_fails_the_bar(self):
        report = RecallReport(cases=33, corpus=28)
        report.hits = {SHIPPED_MODE: {1: 20, 3: 24}}  # 72.7 % hit@3
        with pytest.raises(AssertionError, match="below the 90% bar"):
            _require_bar(report)

    def test_the_score_rides_in_the_failure_message(self):
        report = RecallReport(cases=33, corpus=28)
        report.hits = {SHIPPED_MODE: {1: 0, 3: 0}}
        with pytest.raises(AssertionError) as excinfo:
            _require_bar(report)
        assert "F-5 recall fixture — 33 cases" in str(excinfo.value)

    def test_a_lane_regression_lowers_a_real_score_below_the_bar(self, live_engine):
        # Proof on real data that the bar bites: the lexical lane alone does not
        # clear it, so a change that silently drops the vector lane from the
        # fusion is caught rather than reported.
        fixture = RecallFixture.load(FIXTURE_PATH)
        report = _run(_score(live_engine, fixture, modes=MODE_LANES))
        assert report.rate(SHIPPED_MODE, 3) >= HIT_AT_3_BAR
        if report.rate("lexical", 3) >= HIT_AT_3_BAR:  # pragma: no cover
            pytest.skip(
                "the lexical lane alone now clears the bar — this check is "
                "about the bar, not a property of the fixture"
            )
        with pytest.raises(AssertionError):
            _require_bar(replace(report, hits={SHIPPED_MODE: report.hits["lexical"]}))


def _load_script(module_name: str, relative: str):
    """Import a script as the migration tests do — by path, not as a package."""
    spec = importlib.util.spec_from_file_location(module_name, ROOT / relative)
    assert spec is not None and spec.loader is not None, f"cannot load {relative}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


class TestTheFixtureBuilder:
    """The vectors are derived, and the derivation is reproducible."""

    def test_the_builder_writes_a_decodable_vector_for_every_text(self, tmp_path):
        builder = _load_script(
            "build_memory_recall_fixture", "scripts/build_memory_recall_fixture.py"
        )
        source = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        target = tmp_path / "fixture.json"
        target.write_text(
            json.dumps(
                {
                    "session_id": source["session_id"],
                    "embedder": "stub",
                    "dim": 4,
                    "memories": [source["memories"][0]],
                    "cases": [source["cases"][0]],
                }
            ),
            encoding="utf-8",
        )

        class _StubEmbed:
            dim = 4
            model_name = "stub-embedder"

            async def embed_text(self, text_value: str) -> list[float]:
                return [1.0, 0.0, 0.0, 0.0]

        memories, cases, _written = _run(builder.build(target, _StubEmbed()))
        assert (memories, cases) == (1, 1)
        rebuilt = json.loads(target.read_text(encoding="utf-8"))
        assert rebuilt["embedder"] == "stub-embedder"
        assert rebuilt["dim"] == 4
        assert rebuilt["memories"][0]["vector_dims"] == 4
        assert rebuilt["cases"][0]["vector_dims"] == 4
        fixture = RecallFixture.load(target)
        assert fixture.memories[0].vector == [1.0, 0.0, 0.0, 0.0]
