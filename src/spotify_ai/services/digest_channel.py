"""Delivery of the weekly digest to the channel the owner reads (roadmap G-4).

The item's second half is deliberately *not* "add a webhook": it is **"delivery
through the chosen channel is verified, not configured"**.  So this module makes
three things hard to fake:

* **A delivery is a receipt, not a request.**  Every channel returns a
  :class:`DigestDelivery` built from what the transport actually answered —
  Telegram's ``message_id``, a webhook's HTTP status — and the digest row stores
  that receipt.  No code path reports ``delivered`` without one.
* **Undecided is a state, not a success.**  Roadmap decision 3 (email, Telegram,
  or in-app only?) is still open in ``ROADMAP.md``, so the default
  ``DIGEST_CHANNEL=none`` resolves to **no channel**, and the job records
  ``unconfigured`` with :data:`CHANNEL_DECISION_NOTE`.  The item's remaining half
  is then visible in the data rather than in a commit message.
* **Failure is a value.**  A refused connection, a non-2xx response or a
  ``{"ok": false}`` body becomes ``failed`` with the provider's own words; the
  transport is injectable, so the test suite proves each branch against a real
  local HTTP server and against stand-ins, with no network.

The channel is chosen by configuration only (``resolve_channel``), never by
importing a provider SDK: Telegram is named in the roadmap as the cheapest to
wire, so it is one of two small HTTP shapes here, and a plain webhook covers the
rest.
"""

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Awaitable, Callable, Protocol

logger = logging.getLogger(__name__)

#: The sentence the digest carries while roadmap decision 3 is unanswered.  Kept
#: here so the job, the page and the tests all quote the same one.
CHANNEL_DECISION_NOTE = (
    "roadmap decision 3 is open — Email, Telegram or in-app only? "
    "Set DIGEST_CHANNEL once the owner answers"
)

#: Telegram's API base.  Overridable so a test can point it at a local server.
TELEGRAM_API_BASE = "https://api.telegram.org"

#: ``(status_code, body_text)`` — the whole transport surface.  Injectable so the
#: jobs never open a socket in a test, and so a future provider is one function.
Transport = Callable[[str, dict[str, Any], float], Awaitable[tuple[int, str]]]


@dataclass(frozen=True)
class DigestDelivery:
    """What happened to one delivery attempt, as recorded in the digest row."""

    channel: str
    status: str
    receipt: str | None = None
    detail: str | None = None
    attempted_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def delivered(self) -> bool:
        """Whether the channel confirmed the message with a receipt."""
        return self.status == "delivered"

    @property
    def verified(self) -> bool:
        """Whether delivery was *proven* — the acceptance criterion's wording.

        ``delivered`` is the only verified state: ``failed`` and ``unconfigured``
        both mean the owner's phone did not get a message.
        """
        return self.delivered

    def as_dict(self) -> dict[str, Any]:
        """Serialise for ``learning_runs.details`` and the in-app page."""
        return {
            "channel": self.channel,
            "status": self.status,
            "receipt": self.receipt,
            "detail": self.detail,
            "attempted_at": self.attempted_at.isoformat(),
            "verified": self.verified,
        }


class DigestChannel(Protocol):
    """A destination the digest can be delivered to."""

    name: str

    @property
    def configured(self) -> bool:
        """Whether this channel has everything it needs to attempt a send."""
        ...

    async def deliver(self, subject: str, body: str) -> DigestDelivery:
        """Send one message and report the provider's own receipt."""
        ...


async def httpx_transport(
    url: str, payload: dict[str, Any], timeout: float
) -> tuple[int, str]:
    """POST *payload* as JSON and return ``(status_code, body_text)``.

    Imported lazily: nothing at module import time needs the HTTP stack, which is
    what keeps the digest job importable (and testable) without a network.
    """
    import httpx

    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(url, json=payload)
        return response.status_code, response.text


def _receipt_from_json(body: str) -> str | None:
    """Pull a message id out of a provider's JSON body, if it has one."""
    try:
        data = json.loads(body)
    except TypeError, ValueError:
        return None
    if not isinstance(data, dict):
        return None
    for key in ("message_id", "id"):
        value = data.get(key)
        if value is not None:
            return str(value)
    result = data.get("result")
    if isinstance(result, dict) and result.get("message_id") is not None:
        return str(result["message_id"])
    return None


def _shorten(text: str, limit: int = 300) -> str:
    """One line, bounded — a provider's error page is not a paragraph."""
    flat = " ".join(str(text).split())
    return flat[:limit]


class HttpDigestChannel:
    """A digest channel that is one HTTP POST with a JSON body.

    Subclasses fix the URL and the payload shape; everything about *proving* the
    send — status code, body, receipt — lives here, so both providers fail the
    same way and neither can quietly report success.
    """

    #: Overridden by subclasses; used in the recorded delivery and in errors.
    name = "http"

    def __init__(
        self,
        url: str,
        *,
        transport: Transport | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._url = (url or "").strip()
        self._transport = transport or httpx_transport
        self._timeout = float(timeout)

    @property
    def url(self) -> str:
        """The endpoint a delivery would POST to (empty when unconfigured)."""
        return self._url

    @property
    def configured(self) -> bool:
        """Whether the endpoint is set."""
        return bool(self._url)

    def payload(self, subject: str, body: str) -> dict[str, Any]:
        """The JSON body for one message. Overridden per provider."""
        return {"subject": subject, "text": body}

    def receipt_from(self, status_code: int, body: str) -> str:
        """How the provider's answer is recorded. Overridden per provider."""
        message_id = _receipt_from_json(body)
        return f"http:{status_code}" + (f"#{message_id}" if message_id else "")

    def _ok(self, status_code: int, body: str) -> bool:
        """Whether the provider's answer is a success. Overridden per provider."""
        return 200 <= status_code < 300

    async def deliver(self, subject: str, body: str) -> DigestDelivery:
        """POST the message and turn the answer into a :class:`DigestDelivery`."""
        if not self.configured:
            return DigestDelivery(
                channel=self.name,
                status="unconfigured",
                detail="no endpoint configured",
            )
        try:
            status_code, response_body = await self._transport(
                self._url, self.payload(subject, body), self._timeout
            )
        except Exception as exc:  # noqa: BLE001 — a failed send is a value, not a crash
            logger.warning("Digest delivery via %s raised: %s", self.name, exc)
            return DigestDelivery(
                channel=self.name,
                status="failed",
                detail=f"{type(exc).__name__}: {_shorten(str(exc))}",
            )
        if not self._ok(status_code, response_body):
            return DigestDelivery(
                channel=self.name,
                status="failed",
                detail=f"HTTP {status_code}: {_shorten(response_body)}",
            )
        return DigestDelivery(
            channel=self.name,
            status="delivered",
            receipt=self.receipt_from(status_code, response_body),
        )


class TelegramDigestChannel(HttpDigestChannel):
    """The Telegram Bot API — the channel the roadmap calls cheapest to wire."""

    name = "telegram"

    def __init__(
        self,
        bot_token: str,
        chat_id: str,
        *,
        api_base: str = TELEGRAM_API_BASE,
        transport: Transport | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._chat_id = (chat_id or "").strip()
        token = (bot_token or "").strip()
        url = f"{api_base.rstrip('/')}/bot{token}/sendMessage" if token else ""
        super().__init__(url, transport=transport, timeout=timeout)

    @property
    def configured(self) -> bool:
        """Both halves are required: a token with no chat id sends nowhere."""
        return bool(self._url) and bool(self._chat_id)

    def payload(self, subject: str, body: str) -> dict[str, Any]:
        """Telegram's ``sendMessage`` body.  The subject rides in the text."""
        return {
            "chat_id": self._chat_id,
            "text": f"{subject}\n\n{body}" if subject else body,
            "disable_web_page_preview": True,
        }

    def _ok(self, status_code: int, body: str) -> bool:
        """Telegram answers 200 with ``ok: true`` — a 200 alone is not success."""
        if not super()._ok(status_code, body):
            return False
        try:
            data = json.loads(body)
        except TypeError, ValueError:
            return False
        return bool(isinstance(data, dict) and data.get("ok") is True)

    def receipt_from(self, status_code: int, body: str) -> str:
        """``telegram:<message_id>`` — Telegram's own id for the message."""
        message_id = _receipt_from_json(body)
        return f"telegram:{message_id}" if message_id else f"telegram:http{status_code}"


class WebhookDigestChannel(HttpDigestChannel):
    """A plain JSON POST, for any other channel the owner picks (mail bridge,
    Apprise gateway, a Zapier/IFTTT hook).  A 2xx is the receipt."""

    name = "webhook"

    def payload(self, subject: str, body: str) -> dict[str, Any]:
        """The documented body: subject, text, and the digest's own kind."""
        return {"subject": subject, "text": body, "kind": "digest.weekly"}


def resolve_channel(settings: Any = None) -> DigestChannel | None:
    """Build the configured channel, or ``None`` when there is not one.

    ``None`` is a first-class answer: it is what roadmap decision 3 being open
    *means*, and the job records it as ``unconfigured`` rather than inventing a
    destination.  A half-configured channel (a token with no chat id) is also
    ``None`` — pretending to deliver nowhere is the failure this item removes.
    """
    if settings is None:
        from spotify_ai.config.settings import Settings

        settings = Settings()
    choice = (getattr(settings, "digest_channel", "") or "").strip().lower()
    timeout = float(getattr(settings, "digest_delivery_timeout_seconds", 10.0) or 10.0)

    if choice == "telegram":
        channel: DigestChannel = TelegramDigestChannel(
            getattr(settings, "digest_telegram_bot_token", ""),
            getattr(settings, "digest_telegram_chat_id", ""),
            timeout=timeout,
        )
    elif choice in ("webhook", "http", "https"):
        channel = WebhookDigestChannel(
            getattr(settings, "digest_webhook_url", ""), timeout=timeout
        )
    else:
        return None
    return channel if channel.configured else None
