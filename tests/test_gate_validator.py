"""Tests for WaveGateValidator access control and gate criteria validation."""

from datetime import datetime, timedelta, timezone

import pytest

from spotify_ai.ai.gate_validator import WaveGateValidator
from spotify_ai.ai.handlers import Intent, IntentResult


@pytest.fixture
def validator() -> WaveGateValidator:
    return WaveGateValidator(strict=False)


@pytest.fixture
def strict_validator() -> WaveGateValidator:
    return WaveGateValidator(strict=True)


@pytest.mark.asyncio
async def test_validate_default_permissive(validator: WaveGateValidator) -> None:
    intent_res = IntentResult(intent=Intent.QUERY_DB, confidence=1.0, params={})
    assert await validator.validate(intent_res, {}, session_id="default") is True


@pytest.mark.asyncio
async def test_validate_strict_requires_token(
    strict_validator: WaveGateValidator,
) -> None:
    intent_res = IntentResult(intent=Intent.QUERY_DB, confidence=1.0, params={})
    assert await strict_validator.validate(intent_res, {}, session_id="s1") is False


@pytest.mark.asyncio
async def test_validate_require_auth_flag_requires_token(
    validator: WaveGateValidator,
) -> None:
    intent_res = IntentResult(intent=Intent.QUERY_DB, confidence=1.0, params={})
    assert (
        await validator.validate(intent_res, {"require_auth": True}, session_id="s1")
        is False
    )


@pytest.mark.asyncio
async def test_validate_empty_token_fails(validator: WaveGateValidator) -> None:
    intent_res = IntentResult(intent=Intent.QUERY_DB, confidence=1.0, params={})
    assert await validator.validate(intent_res, {"token": ""}, session_id="s1") is False
    assert (
        await validator.validate(intent_res, {"token": "   "}, session_id="s1") is False
    )


@pytest.mark.asyncio
async def test_validate_epoch_zero_timestamp_fails(
    validator: WaveGateValidator, strict_validator: WaveGateValidator
) -> None:
    intent_res = IntentResult(intent=Intent.QUERY_DB, confidence=1.0, params={})
    # Integer epoch 0 (1970-01-01T00:00:00+00:00)
    assert (
        await validator.validate(
            intent_res,
            {"token": "valid-token", "expires_at": 0},
            session_id="s1",
        )
        is False
    )
    assert (
        await strict_validator.validate(
            intent_res,
            {
                "token": "valid-token",
                "expires_at": 0,
                "scopes": ["user-read-playback-state"],
            },
            session_id="s1",
        )
        is False
    )
    # Float epoch 0.0
    assert (
        await validator.validate(
            intent_res,
            {"token": "valid-token", "expires_at": 0.0},
            session_id="s1",
        )
        is False
    )
    assert (
        await strict_validator.validate(
            intent_res,
            {
                "token": "valid-token",
                "expires_at": 0.0,
                "scopes": ["user-read-playback-state"],
            },
            session_id="s1",
        )
        is False
    )


@pytest.mark.asyncio
async def test_validate_past_and_future_timestamp(
    validator: WaveGateValidator,
) -> None:
    intent_res = IntentResult(intent=Intent.QUERY_DB, confidence=1.0, params={})
    past_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).timestamp()
    future_ts = (datetime.now(timezone.utc) + timedelta(hours=1)).timestamp()

    # Expired past timestamp rejected
    assert (
        await validator.validate(
            intent_res,
            {"token": "valid-token", "expires_at": past_ts},
            session_id="s1",
        )
        is False
    )

    # Future timestamp with valid token approved
    assert (
        await validator.validate(
            intent_res,
            {
                "token": "valid-token",
                "expires_at": future_ts,
                "scopes": ["user-read-playback-state"],
            },
            session_id="s1",
        )
        is True
    )


@pytest.mark.asyncio
async def test_validate_token_and_scope_edge_cases(
    validator: WaveGateValidator,
) -> None:
    intent_res = IntentResult(intent=Intent.QUEUE_CURATE, confidence=1.0, params={})
    # Empty string scopes or empty list rejected when intent requires scopes
    assert (
        await validator.validate(
            intent_res,
            {"token": "valid-token", "scopes": []},
            session_id="s1",
        )
        is False
    )
    assert (
        await validator.validate(
            intent_res,
            {"token": "valid-token", "scopes": ""},
            session_id="s1",
        )
        is False
    )


@pytest.mark.asyncio
async def test_validate_expired_timestamp_fails(validator: WaveGateValidator) -> None:
    intent_res = IntentResult(intent=Intent.QUERY_DB, confidence=1.0, params={})
    expired_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).timestamp()
    assert (
        await validator.validate(
            intent_res,
            {"token": "valid-token", "expires_at": expired_ts},
            session_id="s1",
        )
        is False
    )


@pytest.mark.asyncio
async def test_validate_future_timestamp_passes(validator: WaveGateValidator) -> None:
    intent_res = IntentResult(intent=Intent.QUERY_DB, confidence=1.0, params={})
    future_ts = (datetime.now(timezone.utc) + timedelta(hours=1)).timestamp()
    assert (
        await validator.validate(
            intent_res,
            {
                "token": "valid-token",
                "expires_at": future_ts,
                "scopes": ["user-read-playback-state"],
            },
            session_id="s1",
        )
        is True
    )


@pytest.mark.asyncio
async def test_validate_iso_timestamp(validator: WaveGateValidator) -> None:
    intent_res = IntentResult(intent=Intent.QUERY_DB, confidence=1.0, params={})
    future_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    past_iso = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()

    assert (
        await validator.validate(
            intent_res,
            {
                "token": "valid-token",
                "expires_at": future_iso,
                "scopes": ["user-read-playback-state"],
            },
            session_id="s1",
        )
        is True
    )
    assert (
        await validator.validate(
            intent_res,
            {
                "token": "valid-token",
                "expires_at": past_iso,
                "scopes": ["user-read-playback-state"],
            },
            session_id="s1",
        )
        is False
    )


@pytest.mark.asyncio
async def test_validate_missing_required_scope_fails(
    validator: WaveGateValidator,
) -> None:
    intent_res = IntentResult(intent=Intent.QUEUE_CURATE, confidence=1.0, params={})
    assert (
        await validator.validate(
            intent_res,
            {
                "token": "valid-token",
                "scopes": [
                    "user-read-playback-state"
                ],  # lacks user-modify-playback-state
            },
            session_id="s1",
        )
        is False
    )


@pytest.mark.asyncio
async def test_validate_all_scopes_satisfied_passes(
    validator: WaveGateValidator,
) -> None:
    intent_res = IntentResult(intent=Intent.QUEUE_CURATE, confidence=1.0, params={})
    assert (
        await validator.validate(
            intent_res,
            {
                "token": "valid-token",
                "scopes": "user-modify-playback-state user-read-playback-state",
            },
            session_id="s1",
        )
        is True
    )


@pytest.mark.asyncio
async def test_validate_malformed_iso_timestamp(validator: WaveGateValidator) -> None:
    intent_res = IntentResult(intent=Intent.QUERY_DB, confidence=1.0, params={})
    assert (
        await validator.validate(
            intent_res,
            {"token": "valid-token", "expires_at": "not-a-timestamp"},
            session_id="s1",
        )
        is False
    )


@pytest.mark.asyncio
async def test_validate_unsupported_timestamp_type(
    validator: WaveGateValidator,
) -> None:
    intent_res = IntentResult(intent=Intent.QUERY_DB, confidence=1.0, params={})
    assert (
        await validator.validate(
            intent_res,
            {"token": "valid-token", "expires_at": ["not", "supported"]},
            session_id="s1",
        )
        is False
    )


@pytest.mark.asyncio
async def test_validate_extreme_and_special_numeric_timestamps(
    validator: WaveGateValidator,
) -> None:
    """Extreme and non-finite numeric timestamps must not raise OverflowError or ValueError."""
    intent_res = IntentResult(intent=Intent.QUERY_DB, confidence=1.0, params={})

    extreme_cases = [
        10**25,  # Extreme positive integer timestamp -> OverflowError
        -(10**25),  # Extreme negative integer timestamp -> OverflowError
        float("inf"),  # Positive infinity -> OverflowError
        float("-inf"),  # Negative infinity -> OverflowError
        float("nan"),  # NaN -> ValueError
        1e30,  # Large float -> OverflowError
        -1e30,  # Negative large float -> OverflowError
    ]

    for val in extreme_cases:
        assert (
            await validator.validate(
                intent_res,
                {"token": "valid-token", "expires_at": val},
                session_id="s1",
            )
            is False
        )


@pytest.mark.asyncio
async def test_validate_boolean_timestamp_rejected(
    validator: WaveGateValidator,
) -> None:
    """Boolean timestamps must be rejected and not coerced to int epoch."""
    intent_res = IntentResult(intent=Intent.QUERY_DB, confidence=1.0, params={})
    assert (
        await validator.validate(
            intent_res,
            {"token": "valid-token", "expires_at": True},
            session_id="s1",
        )
        is False
    )
    assert (
        await validator.validate(
            intent_res,
            {"token": "valid-token", "expires_at": False},
            session_id="s1",
        )
        is False
    )
