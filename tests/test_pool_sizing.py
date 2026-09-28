"""The connection pool is derived, not guessed (roadmap I-6, v2's ``E-5``).

The pool is multiplied by Cloud Run's instance count, and Cloud Run scales out on
its own — so the arithmetic has to be *stated* and *checked*, not tuned by hand
per deployment.  Three things are asserted here:

1. the derivation itself: the defaults are the stated arithmetic, the fleet can
   never ask for more connections than the database has, and the inputs that
   would leave an instance without a single connection are refused by name;
2. ``Settings`` uses it: the capacity inputs re-derive the pair, an explicitly
   pinned pair wins but must still fit, and the pair the engines are built with
   is the pair the derivation produced;
3. the numbers live in exactly one place: ``deploy/gcp/scale.env``, the deploy
   config it mirrors (``--max-instances``, ``max_connections``) and the
   ``Settings`` defaults must all agree — a drift between them is a test failure,
   not a surprise at 3 a.m. when Cloud Run scales out.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from spotify_ai.cli.main import main
from spotify_ai.config.pool_sizing import (
    DEFAULT_RESERVE,
    PoolSizing,
    derive_pool_sizing,
)
from spotify_ai.config.settings import Settings

ROOT = Path(__file__).resolve().parent.parent
SCALE_ENV = ROOT / "deploy" / "gcp" / "scale.env"
CLOUDBUILD = ROOT / "deploy" / "gcp" / "cloudbuild.yaml"
DEPLOY_README = ROOT / "deploy" / "gcp" / "README.md"
#: The runbook that creates the Cloud SQL instance, and therefore the file that
#: carries its `max_connections` flag (the deploy config only deploys).
GCP_PLAN = ROOT / "docs" / "gcp-deployment-plan.md"

#: Every setting the derivation reads or writes.  This workspace exports
#: DB_POOL_SIZE / DB_MAX_OVERFLOW (a pinned pair), so a test that wants to see
#: the derivation has to clear them first — and a test that does not care still
#: gets a consistent pair, because an explicit pair is honoured.
POOL_ENV_VARS = (
    "CLOUD_RUN_MAX_INSTANCES",
    "DB_MAX_CONNECTIONS",
    "DB_CONNECTION_RESERVE",
    "DB_POOL_SIZE",
    "DB_MAX_OVERFLOW",
)


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    """An environment that says nothing about pooling, derived or explicit.

    Clearing the exported variables is not enough on its own: `Settings` also
    reads `.env` (a path relative to the working directory) and the checkout's
    own `.env` carries the pinned pair, so the CLI saw 5/5 and the derivation
    looked broken.  Running from an empty directory leaves no env file to read,
    which is the environment this test is about.
    """
    for name in POOL_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    return monkeypatch


def _scale_env() -> dict[str, int]:
    values: dict[str, int] = {}
    for line in SCALE_ENV.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = int(value.strip())
    return values


class TestDerivation:
    def test_the_defaults_are_the_stated_arithmetic(self) -> None:
        plan = derive_pool_sizing(max_instances=3, max_connections=100, reserve=10)
        assert plan.usable == 90
        assert plan.per_instance == 30
        assert plan.pool_size == 20
        assert plan.max_overflow == 10
        assert plan.worst_case == 100
        assert plan.fits is True

    @pytest.mark.parametrize("instances", [1, 2, 3, 5, 8, 13, 21])
    @pytest.mark.parametrize("connections", [20, 25, 50, 100, 200, 500])
    def test_the_fleet_never_asks_for_more_than_the_cap(
        self, instances: int, connections: int
    ) -> None:
        if connections - DEFAULT_RESERVE < instances:
            # Deriving a pool for these is *refused* (see the test below), so
            # there is no plan to check the invariant on.
            pytest.skip(f"{connections} connections cannot serve {instances} instances")
        plan = derive_pool_sizing(
            max_instances=instances,
            max_connections=connections,
            reserve=DEFAULT_RESERVE,
        )
        assert plan.fits
        assert plan.worst_case <= connections
        assert plan.per_instance * instances <= plan.usable
        assert plan.pool_size >= 1
        assert plan.max_overflow >= 0
        assert plan.pool_size + plan.max_overflow == plan.per_instance

    def test_the_pool_holds_two_thirds_and_overflow_takes_the_rest(self) -> None:
        plan = derive_pool_sizing(max_instances=3, max_connections=100, reserve=10)
        assert plan.pool_size == -(-plan.per_instance * 2 // 3)
        assert plan.max_overflow == plan.per_instance - plan.pool_size

    def test_more_instances_share_the_same_budget(self) -> None:
        per_instance = [
            derive_pool_sizing(
                max_instances=n, max_connections=100, reserve=10
            ).per_instance
            for n in range(1, 10)
        ]
        assert per_instance == sorted(per_instance, reverse=True)

    def test_a_bigger_cap_allows_a_bigger_pool(self) -> None:
        small = derive_pool_sizing(max_instances=3, max_connections=50, reserve=10)
        large = derive_pool_sizing(max_instances=3, max_connections=500, reserve=10)
        assert small.pool_size < large.pool_size

    def test_a_cap_that_cannot_serve_the_fleet_is_refused_by_name(self) -> None:
        with pytest.raises(ValueError) as excinfo:
            derive_pool_sizing(max_instances=20, max_connections=25, reserve=10)
        message = str(excinfo.value)
        assert "max_connections=25" in message
        assert "reserve=10" in message
        assert "20 instance(s)" in message
        assert "one connection per instance" in message

    def test_zero_instances_is_refused(self) -> None:
        with pytest.raises(ValueError, match="at least 1"):
            derive_pool_sizing(max_instances=0, max_connections=100, reserve=10)

    def test_a_negative_reserve_is_refused(self) -> None:
        with pytest.raises(ValueError, match="must not be negative"):
            derive_pool_sizing(max_instances=1, max_connections=100, reserve=-1)

    def test_describe_states_the_arithmetic_not_just_the_answer(self) -> None:
        text = derive_pool_sizing(
            max_instances=3, max_connections=100, reserve=10
        ).describe()
        assert "90  (100 - 10)" in text
        assert "30  (90 // 3)" in text
        assert "20" in text and "10" in text
        assert "(3 * 30 + 10) <= 100  OK" in text

    def test_describe_marks_a_plan_that_does_not_fit(self) -> None:
        oversized = PoolSizing(
            max_instances=3,
            max_connections=100,
            reserve=10,
            pool_size=100,
            max_overflow=10,
        )
        assert oversized.fits is False
        assert "OVER BUDGET" in oversized.describe()


class TestSettingsDerivation:
    def test_the_settings_defaults_are_the_derived_pair(
        self, clean_env: pytest.MonkeyPatch
    ) -> None:
        settings = Settings(_env_file=None)
        plan = derive_pool_sizing(
            max_instances=settings.cloud_run_max_instances,
            max_connections=settings.db_max_connections,
            reserve=settings.db_connection_reserve,
        )
        assert (settings.db_pool_size, settings.db_max_overflow) == (
            plan.pool_size,
            plan.max_overflow,
        )
        assert settings.pool_sizing() == plan

    def test_more_instances_re_derive_a_smaller_pool(
        self, clean_env: pytest.MonkeyPatch
    ) -> None:
        clean_env.setenv("CLOUD_RUN_MAX_INSTANCES", "6")
        settings = Settings(_env_file=None)
        assert (settings.db_pool_size, settings.db_max_overflow) == (10, 5)
        assert settings.pool_sizing().worst_case <= settings.db_max_connections

    def test_a_smaller_cap_re_derives_a_smaller_pool(
        self, clean_env: pytest.MonkeyPatch
    ) -> None:
        clean_env.setenv("DB_MAX_CONNECTIONS", "50")
        settings = Settings(_env_file=None)
        assert (settings.db_pool_size, settings.db_max_overflow) == (9, 4)
        assert settings.pool_sizing().worst_case == 49

    def test_an_explicit_pair_is_honoured(self, clean_env: pytest.MonkeyPatch) -> None:
        clean_env.setenv("DB_POOL_SIZE", "7")
        clean_env.setenv("DB_MAX_OVERFLOW", "3")
        settings = Settings(_env_file=None)
        assert (settings.db_pool_size, settings.db_max_overflow) == (7, 3)

    def test_an_explicit_pair_that_does_not_fit_is_refused(
        self, clean_env: pytest.MonkeyPatch
    ) -> None:
        clean_env.setenv("DB_POOL_SIZE", "50")
        clean_env.setenv("DB_MAX_OVERFLOW", "50")
        with pytest.raises(ValidationError) as excinfo:
            Settings(_env_file=None)
        message = str(excinfo.value)
        assert "connection pool over budget" in message
        assert "(3 * 100 + 10) <= 100" in message  # the arithmetic is in the error

    def test_an_impossible_cap_fails_at_startup_not_at_scale_out(
        self, clean_env: pytest.MonkeyPatch
    ) -> None:
        clean_env.setenv("DB_MAX_CONNECTIONS", "20")
        clean_env.setenv("DB_CONNECTION_RESERVE", "18")
        with pytest.raises(ValidationError, match="cannot serve a request"):
            Settings(_env_file=None)

    def test_both_engines_are_built_from_the_derived_pair(self) -> None:
        """The derivation reaches the engines, not just the settings object.

        No environment clearing here on purpose: the engines in
        ``db.session`` are built once, at import, from whatever environment this
        process has — so the comparison is against the settings this same
        environment produces, pinned pair or derived one.
        """
        import spotify_ai.db.session as session_module

        settings = Settings()
        assert session_module.async_engine.pool.size() == settings.db_pool_size
        assert session_module.sync_engine.pool.size() == settings.db_pool_size
        assert (
            session_module.async_engine.pool._max_overflow == settings.db_max_overflow
        )


class TestDeployConfigAgreement:
    """One source of truth for the capacity numbers, or a failing test."""

    def test_scale_env_states_the_three_numbers(self) -> None:
        values = _scale_env()
        assert values["MAX_INSTANCES"] == 3
        assert values["DB_MAX_CONNECTIONS"] == 100
        assert values["DB_CONNECTION_RESERVE"] == DEFAULT_RESERVE

    def test_scale_env_agrees_with_the_settings_defaults(
        self, clean_env: pytest.MonkeyPatch
    ) -> None:
        values = _scale_env()
        settings = Settings(_env_file=None)
        assert settings.cloud_run_max_instances == values["MAX_INSTANCES"]
        assert settings.db_max_connections == values["DB_MAX_CONNECTIONS"]
        assert settings.db_connection_reserve == values["DB_CONNECTION_RESERVE"]

    def test_the_deploy_config_agrees_with_scale_env(self) -> None:
        values = _scale_env()
        cloudbuild = CLOUDBUILD.read_text()
        assert f"--max-instances={values['MAX_INSTANCES']}" in cloudbuild
        # The deployed app derives from the deployed numbers, so they are passed.
        assert f"CLOUD_RUN_MAX_INSTANCES={values['MAX_INSTANCES']}" in cloudbuild
        assert f"DB_MAX_CONNECTIONS={values['DB_MAX_CONNECTIONS']}" in cloudbuild

    def test_the_runbook_that_creates_the_instance_agrees_with_scale_env(self) -> None:
        values = _scale_env()
        plan = GCP_PLAN.read_text()
        assert f"max_connections={values['DB_MAX_CONNECTIONS']}" in plan

    def test_the_deploy_readme_points_at_the_derivation(self) -> None:
        text = DEPLOY_README.read_text()
        assert "scale.env" in text
        assert "pool_sizing" in text
        assert "pool-plan" in text


class TestCli:
    def test_pool_plan_prints_the_derivation(
        self, clean_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        main(["pool-plan"])
        out = capsys.readouterr().out
        assert "Cloud Run maxScale" in out
        assert "per instance (pool + overflow)       : 30" in out
        assert "DB_POOL_SIZE    : 20" in out
        assert "<= 100  OK" in out

    def test_pool_plan_json_is_machine_readable(
        self, clean_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        main(["pool-plan", "--json"])
        payload = json.loads(capsys.readouterr().out)
        assert payload["pool_size"] == 20
        assert payload["max_overflow"] == 10
        assert payload["worst_case"] == 100
        assert payload["fits"] is True

    def test_pool_plan_reports_an_explicit_pair(
        self, clean_env: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        clean_env.setenv("DB_POOL_SIZE", "7")
        clean_env.setenv("DB_MAX_OVERFLOW", "3")
        main(["pool-plan", "--json"])
        payload = json.loads(capsys.readouterr().out)
        assert payload["pool_size"] == 7 and payload["max_overflow"] == 3
