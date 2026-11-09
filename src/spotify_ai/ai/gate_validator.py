"""Wave Gate Validator for validating gate criteria before advancing waves."""

import logging
from datetime import datetime, timezone
from typing import Any

from spotify_ai.ai.handlers import Intent, IntentResult
from spotify_ai.services.spotify_scopes import parse_scopes

logger = logging.getLogger(__name__)

#: Default required scopes per intent for gate access control
INTENT_REQUIRED_SCOPES: dict[Intent, tuple[str, ...]] = {
    Intent.QUEUE_CURATE: ("user-modify-playback-state",),
    Intent.QUERY_DB: ("user-read-playback-state",),
    Intent.STORE_MEMORY: ("user-read-private",),
    Intent.RECALL_MEMORY: ("user-read-private",),
    Intent.RECOMMEND: ("user-read-private",),
    Intent.AGENTIC_RECOMMEND: ("user-read-private",),
    Intent.DISCOVER: ("user-read-private",),
    Intent.TASTE: ("user-read-playback-state",),
    Intent.NOSTALGIA: ("user-read-playback-state",),
    Intent.GAP_ANALYSIS: ("user-read-playback-state",),
}


def _extract_param(params: dict[str, Any], *keys: str) -> Any:
    """Extract first non-None value for the provided keys from params."""
    for key in keys:
        if key in params and params[key] is not None:
            return params[key]
    return None


class WaveGateValidator:
    """Validates gate criteria before allowing an AI workflow wave to advance.

    Enforces token existence, session expiration timestamp against UTC now,
    and required scopes for the requested intent.
    """

    def __init__(self, strict: bool = False) -> None:
        """Initialise the validator.

        Args:
            strict: If True, reject requests lacking tokens even in default/test sessions.
                    If False (default), allow unauthenticated fallback when no token is supplied.
        """
        self.strict = strict

    async def validate(
        self,
        intent_result: IntentResult,
        params: dict[str, Any],
        session_id: str,
    ) -> bool:
        """Validate gate criteria for the given intent and parameters.

        Args:
            intent_result: The classified intent result.
            params: Parameters for the handler execution.
            session_id: Current session identifier.

        Returns:
            True if all gate criteria pass, False otherwise.
        """
        logger.info(
            "Validating gate criteria for intent=%s, session_id=%s",
            intent_result.intent.value,
            session_id,
        )

        # 1. Token Existence Check
        token = _extract_param(
            params, "token", "access_token", "session_token", "auth_token"
        )
        require_auth = self.strict or bool(params.get("require_auth", False))

        if token is not None:
            if not isinstance(token, str) or not token.strip():
                logger.warning(
                    "Gate validation rejected: token is empty or invalid for session_id=%s",
                    session_id,
                )
                return False

        if require_auth and token is None:
            logger.warning(
                "Gate validation rejected: missing token for session_id=%s, intent=%s",
                session_id,
                intent_result.intent.value,
            )
            return False

        # 2. Session Expiration Timestamp Check against UTC Now
        expires_at = _extract_param(
            params, "expires_at", "exp", "session_expires_at"
        )
        if expires_at is not None:
            now_utc = datetime.now(timezone.utc)
            exp_dt: datetime | None = None

            if isinstance(expires_at, bool):
                logger.warning(
                    "Gate validation rejected: unsupported expires_at type: bool for session_id=%s",
                    session_id,
                )
                return False
            elif isinstance(expires_at, (int, float)):
                try:
                    exp_dt = datetime.fromtimestamp(expires_at, tz=timezone.utc)
                except (OverflowError, ValueError, OSError):
                    logger.warning(
                        "Gate validation rejected: invalid numeric timestamp for expires_at: %r",
                        expires_at,
                    )
                    return False
            elif isinstance(expires_at, datetime):
                exp_dt = (
                    expires_at
                    if expires_at.tzinfo is not None
                    else expires_at.replace(tzinfo=timezone.utc)
                )
            elif isinstance(expires_at, str):
                try:
                    exp_dt = datetime.fromisoformat(expires_at)
                    if exp_dt.tzinfo is None:
                        exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                except ValueError:
                    logger.warning(
                        "Gate validation rejected: invalid ISO timestamp for expires_at: %r",
                        expires_at,
                    )
                    return False
            else:
                logger.warning(
                    "Gate validation rejected: unsupported expires_at type: %s",
                    type(expires_at),
                )
                return False

            if exp_dt <= now_utc:
                logger.warning(
                    "Gate validation rejected: session expired at %s (UTC now is %s) for session_id=%s",
                    exp_dt.isoformat(),
                    now_utc.isoformat(),
                    session_id,
                )
                return False

        # 3. Required Scopes Check
        required_scopes = params.get(
            "required_scopes",
            INTENT_REQUIRED_SCOPES.get(intent_result.intent, ()),
        )
        if required_scopes:
            granted_raw = _extract_param(params, "scopes", "granted_scopes")
            if granted_raw is not None:
                granted = parse_scopes(granted_raw) or frozenset()
                missing = set(required_scopes) - granted
                if missing:
                    logger.warning(
                        "Gate validation rejected: missing required scopes %s for intent %s",
                        sorted(missing),
                        intent_result.intent.value,
                    )
                    return False
            elif require_auth:
                logger.warning(
                    "Gate validation rejected: no scopes provided when auth is required for intent %s",
                    intent_result.intent.value,
                )
                return False

        logger.info(
            "Gate validation passed for intent=%s, session_id=%s",
            intent_result.intent.value,
            session_id,
        )
        return True
