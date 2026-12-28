"""Application settings loaded from environment variables.

All env vars are documented in ``.env.example``.  Variables use the same
env-file naming convention as the original ``RDS_*`` fields; new cloud-provider
fields follow ``CLOUD_PROVIDER`` / ``OCI_*`` / ``ALIBABA_*`` patterns.
"""

import json
import logging
import os
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from pydantic import computed_field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from spotify_ai.config.pool_sizing import (
    DEFAULT_RESERVE,
    PoolSizing,
    derive_pool_sizing,
)

logger = logging.getLogger(__name__)


def dsn_for(settings: "Settings", *, async_driver: bool = False) -> str:
    """The DSN ``db.session`` connects with for *settings*' provider.

    This is the one description of a connection string in the codebase: both of
    ``db.session``'s engines are built from it, and so is the anchor probe
    (:func:`derived_data_anchor_date`), so the app's engines and the probe can
    never disagree about where the data lives.

    Raises:
        ValueError: When *cloud_provider* is unrecognised — delegated to
            :meth:`Settings.get_db_config`, which is the thing that knows which
            providers exist.
    """
    provider = settings.cloud_provider.lower()
    if provider == "aws":
        return settings.rds_async_dsn if async_driver else settings.rds_dsn
    cfg = settings.get_db_config()
    if provider == "oracle":
        driver = "oracle+oracledb_async" if async_driver else "oracle+oracledb"
        return (
            f"{driver}://{cfg['username']}:{cfg['password']}@{cfg['host']}:"
            f"{cfg['port']}/{cfg.get('service_name', cfg['database'])}"
        )
    driver = "postgresql+asyncpg" if async_driver else "postgresql"
    return (
        f"{driver}://{cfg['username']}:{cfg['password']}"
        f"@{cfg['host']}:{cfg['port']}/{cfg['database']}"
    )


def sync_dsn_for(settings: "Settings") -> Optional[str]:
    """The sync DSN the anchor probe may use, or ``None`` when there is none.

    Never raises and never hands back a half-built string: a provider
    :meth:`Settings.get_db_config` does not accept, or an address without a host
    or a database, yields ``None`` — the caller then leaves the queries' own
    data-derived default in force instead of failing a request.
    """
    try:
        cfg = settings.get_db_config()
        dsn = dsn_for(settings)
    except ValueError, KeyError:
        return None
    if not cfg.get("database") or not cfg.get("host"):
        return None
    return dsn


def derived_data_anchor_date(dsn: Optional[str]) -> Optional[date]:
    """The newest play in the database, as a ``date`` (roadmap A-7 / KI-006).

    What "recent" means when ``DATA_ANCHOR_DATE`` is not configured: the same
    value the trailing-window queries' own
    ``(SELECT MAX(anchor_play.ts) FROM listening_history anchor_play)`` fallback
    computes.  Any failure — unreachable database, empty table, unusable DSN —
    yields ``None`` and the queries' own fallback stays in force, so this can
    never silently produce an empty "this month".

    The probe must never raise, and ``Settings()`` construction never reaches
    it: :meth:`Settings.effective_data_anchor_date` calls it lazily, so the
    test suite, the CLI and an offline machine all still construct ``Settings``
    without a database.
    """
    if not dsn:
        return None
    from sqlalchemy import create_engine, text

    # Bound the probe's connect attempt with the same single definition the
    # app's engines use (KI-022): a blackholed host must not hang this either,
    # or the first page that asks for the anchor never answers.  Imported here,
    # not at module scope, because db.session imports this module.
    from spotify_ai.db.session import _connect_args

    engine: Any = None
    try:
        engine = create_engine(dsn, pool_pre_ping=True, connect_args=_connect_args(dsn))

        with engine.connect() as conn:
            value = conn.execute(
                text(
                    "SELECT CAST(MAX(anchor_play.ts) AS DATE) "
                    "FROM listening_history anchor_play"
                )
            ).scalar()
    except Exception:  # noqa: BLE001 — an unusable DSN must not break a request
        return None
    finally:
        if engine is not None:
            engine.dispose()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


@lru_cache(maxsize=16)
def _derived_anchor_cached(dsn: Optional[str]) -> Optional[date]:
    """``derived_data_anchor_date`` memoised per DSN — one probe per process.

    Every page and endpoint asks for the anchor; the newest play cannot change
    under a running process without new data arriving, and the probe is a single
    indexed ``MAX(ts)``, so it runs once per distinct DSN.
    """
    return derived_data_anchor_date(dsn)


class Settings(BaseSettings):
    """Pydantic BaseSettings for the Spotify AI platform.

    Env vars are loaded from a ``.env`` file at the project root and from the
    process environment.  All fields are populated by their uppercase name or
    by the prefixes listed below.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ── Cloud Provider Selection ────────────────────────────────────────────
    # One of: aws, oracle, alibaba, azure, google
    cloud_provider: str = "aws"

    # ── PostgreSQL / RDS (legacy, used when cloud_provider = "aws") ─────────
    rds_host: str = "localhost"
    rds_port: int = 5432
    rds_db: str = "spotify"
    rds_user: str = ""
    rds_password: str = ""
    rds_region: str = "us-east-1"

    @computed_field
    def rds_dsn(self) -> str:
        """PostgreSQL DSN built from the RDS_* fields."""
        return (
            f"postgresql://{self.rds_user}:{self.rds_password}"
            f"@{self.rds_host}:{self.rds_port}/{self.rds_db}"
        )

    @computed_field
    def rds_async_dsn(self) -> str:
        """Async PostgreSQL DSN (uses asyncpg-style scheme)."""
        return self.rds_dsn.replace("postgresql://", "postgresql+asyncpg://", 1)

    # ── Oracle Cloud Database (cloud_provider = "oracle") ──────────────────
    oracle_host: str = ""
    oracle_port: int = 1521
    oracle_db: str = "spotify"
    oracle_user: str = ""
    oracle_password: str = ""
    oracle_service_name: str = ""
    oracle_region: str = "us-ashburn-1"

    # ── Alibaba Cloud PolarDB (cloud_provider = "alibaba") ──────────────────
    alibaba_host: str = ""
    alibaba_port: int = 5432
    alibaba_db: str = "spotify"
    alibaba_user: str = ""
    alibaba_password: str = ""
    alibaba_region: str = "cn-hangzhou"

    # ── Azure Database for PostgreSQL (cloud_provider = "azure") ───────────
    azure_host: str = ""
    azure_port: int = 5432
    azure_db: str = "spotify"
    azure_user: str = ""
    azure_password: str = ""
    azure_region: str = "eastus"

    # ── Google Cloud SQL for PostgreSQL (cloud_provider = "google") ─────────
    gcp_host: str = ""
    gcp_port: int = 5432
    gcp_db: str = "spotify"
    gcp_user: str = ""
    gcp_password: str = ""
    gcp_project_id: str = ""
    gcp_region: str = "us-central1"

    # ── Connection pool sizing (roadmap I-6, v2's E-5) ───────────────────────
    # The pool is *derived* from the fleet size and the database's own cap, not
    # chosen per deployment: Cloud Run multiplies the pool by an instance count
    # the app does not control, so a pool that is fine on one instance exhausts
    # the database at maxScale.  ``config.pool_sizing`` holds the arithmetic and
    # ``settings.pool_sizing()`` states its result; the three lines below are the
    # inputs it reads, and they mirror ``deploy/gcp/scale.env``.
    #
    # Defaults derive to DB_POOL_SIZE=20 / DB_MAX_OVERFLOW=10 with maxScale=3
    # against ``max_connections=100``: 3 x 30 + 10 reserved = 100.  Setting any
    # of the three inputs re-derives the pair, unless the pair is itself set
    # explicitly — in which case the pair wins, and is still checked to fit.
    cloud_run_max_instances: int = 3
    db_max_connections: int = 100
    db_connection_reserve: int = DEFAULT_RESERVE
    db_pool_size: int = 20
    db_max_overflow: int = 10

    @model_validator(mode="after")
    def _derive_pool_sizing(self) -> "Settings":
        """Resolve the pool pair from the capacity inputs, then check it fits.

        Setting any of the three capacity inputs re-derives the pair, because
        those inputs *are* the deployment's shape.  An explicitly set
        ``DB_POOL_SIZE`` / ``DB_MAX_OVERFLOW`` wins over the derivation — an
        operator pinning a number is making a decision, not making a mistake —
        but the result is still checked.

        The check is the point of the item: the fleet's worst case (every
        instance holding its pool *and* its whole overflow) plus the reserve must
        stay at or under ``DB_MAX_CONNECTIONS``.  An oversubscribed pool is
        invisible until Cloud Run scales out, and then it is the database
        refusing connections to a request that used to work.
        """
        inputs = {
            "cloud_run_max_instances",
            "db_max_connections",
            "db_connection_reserve",
        }
        stated = {"db_pool_size", "db_max_overflow"}
        if self.model_fields_set & inputs and not self.model_fields_set & stated:
            plan = derive_pool_sizing(
                max_instances=self.cloud_run_max_instances,
                max_connections=self.db_max_connections,
                reserve=self.db_connection_reserve,
            )
            self.db_pool_size = plan.pool_size
            self.db_max_overflow = plan.max_overflow

        plan = self.pool_sizing()
        if not plan.fits:
            raise ValueError(
                "connection pool over budget: raise DB_MAX_CONNECTIONS, lower "
                "DB_POOL_SIZE/DB_MAX_OVERFLOW, lower DB_CONNECTION_RESERVE, or "
                "lower the Cloud Run maxScale — the fleet plus the reserve must "
                f"fit inside {self.db_max_connections} connections\n" + plan.describe()
            )
        return self

    def pool_sizing(self) -> PoolSizing:
        """The resolved connection-pool plan, with the arithmetic that produced it."""
        return PoolSizing(
            max_instances=self.cloud_run_max_instances,
            max_connections=self.db_max_connections,
            reserve=self.db_connection_reserve,
            pool_size=self.db_pool_size,
            max_overflow=self.db_max_overflow,
        )

    # ── Database connect timeout (KI-022) ───────────────────────────────────
    # A host that blackholes packets (neither refuses nor answers) would
    # otherwise block the connect attempt forever, so the app never answers —
    # a hung database is indistinguishable from a slow page.  Every engine in
    # ``db/session.py`` bounds its connect attempt with this many seconds, which
    # turns the silence into the *same* honest "Database unavailable"
    # degradation a refused connection already produces.  Small and tuneable:
    # raise it per deployment if a slow network needs a longer handshake.
    db_connect_timeout_seconds: int = 5

    # ── Display timezone (C-7) ─────────────────────────────────────────────
    # Timezone used for hour-of-day listening patterns and clock calculations.
    # Default is UTC; can be set to any IANA timezone (e.g. "Europe/Stockholm").
    display_timezone: str = "UTC"

    # ── LLM Provider Selection ──────────────────────────────────────────────
    # One of: proxy, bedrock, oracle_genai, alibaba_tongyi, azure_openai, google_vertexai
    llm_provider: str = "proxy"

    # ── Hindsight memory (F-6b) ─────────────────────────────────────────────
    # Hindsight answers semantic recall by default against the local daemon
    # while Postgres stays the system of record.  Set ``HINDSIGHT_URL=off`` or
    # empty string to disable external Hindsight and run Postgres-only recall.
    hindsight_url: str = "http://127.0.0.1:8888"
    hindsight_bank: str = "spotify-ai"
    # Hindsight reranks and calls an extraction LLM, so a healthy recall takes
    # ~2-4s; racing it against the 50ms Postgres lane meant it was cancelled
    # every time.  Give the daemon this long before taking the Postgres fallback.
    hindsight_recall_wait_seconds: float = 6.0
    hindsight_recall_query_max_chars: int = 1600

    # ── Runtime settings (per-request model selection) ──────────────────────
    # JSON file where the UI persists the provider/model/key chosen at runtime.
    # Defaults to the user config dir; on AWS it points at the mounted volume.
    runtime_dir: str = "~/.config/spotify-ai"

    # ── LLM Provider: Proxy (LiteLLM) ────────────────────────────────────────
    proxy_endpoint: str = "http://localhost:4000/v1/chat/completions"
    proxy_token: str = ""
    proxy_model: str = "gemini-2.5-flash"

    # ── OpenAI-compatible rails (self-hosted LiteLLM + OpenCode Go) ─────────
    # ``llm_provider="openai_compatible"`` talks plain OpenAI /v1 to these two
    # rails in order: LLM_* first (the LiteLLM gateway on the app host), then
    # LLM_FALLBACK_* (OpenCode Go direct) when the gateway errors or is down.
    llm_base_url: str = "http://127.0.0.1:4000/v1"
    llm_endpoint: str = ""  # full .../v1/chat/completions URL; wins over llm_base_url
    llm_api_key: str = ""
    llm_model: str = "spotify-chat"
    llm_session_id: str = "spotify-ai"
    llm_headers: str = ""  # JSON object, merged into the primary rail headers
    llm_fallback_base_url: str = ""
    llm_fallback_endpoint: str = ""
    llm_fallback_api_key: str = ""
    llm_fallback_model: str = ""
    llm_fallback_headers: str = ""  # JSON object for the fallback rail

    @staticmethod
    def _to_base_url(url: str) -> str:
        """Strip a trailing ``/chat/completions`` so both spellings work."""
        cleaned = (url or "").strip().rstrip("/")
        for suffix in ("/chat/completions", "/completions", "/chat"):
            if cleaned.endswith(suffix):
                return cleaned[: -len(suffix)]
        return cleaned

    @property
    def llm_resolved_base_url(self) -> str:
        """Primary rail base URL, accepting the full-endpoint spelling."""
        return self._to_base_url(self.llm_endpoint or self.llm_base_url)

    @property
    def llm_resolved_fallback_base_url(self) -> str:
        """Fallback rail base URL, accepting the full-endpoint spelling."""
        return self._to_base_url(
            self.llm_fallback_endpoint or self.llm_fallback_base_url
        )

    @property
    def llm_extra_headers(self) -> dict[str, str]:
        """Extra headers for the primary rail (OpenCode Go wants a session id)."""
        headers: dict[str, str] = {}
        if self.llm_headers:
            try:
                parsed = json.loads(self.llm_headers)
                if isinstance(parsed, dict):
                    headers.update({str(k): str(v) for k, v in parsed.items()})
            except json.JSONDecodeError:
                logger.warning("LLM_HEADERS is not valid JSON; ignoring")
        if self.llm_session_id:
            headers.setdefault("x-opencode-session", self.llm_session_id)
        return headers

    @property
    def llm_fallback_extra_headers(self) -> dict[str, str]:
        """Extra headers for the fallback rail."""
        if not self.llm_resolved_fallback_base_url:
            return {}
        headers: dict[str, str] = {}
        if self.llm_fallback_headers:
            try:
                parsed = json.loads(self.llm_fallback_headers)
                if isinstance(parsed, dict):
                    headers.update({str(k): str(v) for k, v in parsed.items()})
            except json.JSONDecodeError:
                logger.warning("LLM_FALLBACK_HEADERS is not valid JSON; ignoring")
        headers.setdefault("x-opencode-session", self.llm_session_id or "spotify-ai")
        return headers

    # ── OpenAI compatibility (LiteLLM / proxy auth) ─────────────────────────
    openai_api_key: str = ""
    openai_base_url: str = ""

    # ── Embedding model (real embedder, not LLM-prompted arrays) ─────────────
    # Model must be supported by fastembed. Default: BAAI/bge-base-en-v1.5 (768d).
    embedding_model: str = "BAAI/bge-base-en-v1.5"
    embedding_dim: int = 768

    # ── LLM Provider: AWS Bedrock ────────────────────────────────────────────
    bedrock_claude_model_id: str = "anthropic.claude-sonnet-5-v2:0"
    bedrock_fallback_model_id: str = "amazon.nova-lite-v1:0"
    bedrock_model_id: str = ""  # Backward compat alias for bedrock_claude_model_id
    bedrock_region: str = "us-east-1"

    @model_validator(mode="after")
    def _resolve_bedrock_claude_model(self) -> "Settings":
        if not self.bedrock_claude_model_id:
            self.bedrock_claude_model_id = (
                self.bedrock_model_id or "anthropic.claude-sonnet-5-v2:0"
            )
        return self

    # ── LLM Provider: Oracle Cloud Generative AI ─────────────────────────────
    oci_genai_endpoint: str = ""
    oci_genai_compartment_id: str = ""
    oci_genai_model_id: str = "cohere.command-r-plus"

    # ── LLM Provider: Alibaba Cloud Tongyi Lab ───────────────────────────────
    alibaba_genai_api_key: str = ""
    alibaba_genai_endpoint: str = ""
    alibaba_genai_model_id: str = "qwen-plus"

    # ── LLM Provider: Azure OpenAI Service ───────────────────────────────────
    azure_openai_endpoint: str = ""
    azure_openai_api_key: str = ""
    azure_openai_deployment_name: str = ""
    azure_openai_api_version: str = "2024-02-15-preview"

    # ── LLM Provider: Google Vertex AI ───────────────────────────────────────
    gcp_vertexai_project_id: str = ""
    gcp_vertexai_location: str = "us-central1"
    gcp_vertexai_model_id: str = "gemini-1.5-pro"

    # ── LLM Provider: Google Gen AI SDK (Vertex AI, thinking models) ──────────
    # ``google_genai`` uses the modern google-genai SDK and is the chat rail for
    # Gemini 3.x thinking models.  Project/model come from the Vertex fields
    # above; the location defaults to the global endpoint, which is what the
    # 3.x models are served from.
    gcp_genai_location: str = "global"

    # ── Chat failover rail (any OpenAI-compatible endpoint) ──────────────────
    # Used when the primary chat provider fails.  Point it at OpenCode Go or any
    # other OpenAI-compatible gateway; leave the endpoint empty to disable.
    llm_fallback_provider: str = "openai_compatible"

    # ── Background / learning rail ───────────────────────────────────────────
    # High-volume, non-interactive work (enrichment, vibe vectors, memory
    # extraction, digests) runs here instead of the interactive chat model.  The
    # default points at the LiteLLM proxy with its rotating Gemini key pool.
    llm_background_provider: str = "openai_compatible"
    llm_background_endpoint: str = "http://127.0.0.1:8000/v1/chat/completions"
    llm_background_model: str = "gemini-flash-proxy"
    llm_background_api_key: str = ""
    llm_background_headers: str = ""
    llm_background_timeout_seconds: int = 180

    @staticmethod
    def _parse_headers(raw: str) -> dict[str, str]:
        """Parse a JSON object of extra request headers, ignoring bad input."""
        if not raw or not raw.strip():
            return {}
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        if not isinstance(parsed, dict):
            return {}
        return {str(k): str(v) for k, v in parsed.items()}

    # ── Cloud Storage Provider ───────────────────────────────────────────────
    # Defaults to the same value as cloud_provider
    cloud_storage_provider: str = ""

    # ── Cloud Storage: AWS S3 ────────────────────────────────────────────────
    s3_bucket: str = ""
    s3_region: str = "us-east-1"
    s3_prefix: str = "spotify-ai/"

    # ── Cloud Storage: Oracle Object Storage ─────────────────────────────────
    oracle_namespace: str = ""
    oracle_bucket: str = ""
    oracle_storage_region: str = "us-ashburn-1"
    oracle_storage_prefix: str = "spotify-ai/"

    # ── Cloud Storage: Alibaba Cloud OSS ─────────────────────────────────────
    alibaba_oss_bucket: str = ""
    alibaba_oss_region: str = "oss-cn-hangzhou"
    alibaba_oss_endpoint: str = ""
    alibaba_oss_prefix: str = "spotify-ai/"
    alibaba_access_key_id: str = ""
    alibaba_access_key_secret: str = ""

    # ── Cloud Storage: Azure Blob ────────────────────────────────────────────
    azure_storage_account: str = ""
    azure_container_name: str = ""
    azure_storage_key: str = ""
    azure_storage_prefix: str = "spotify-ai/"

    # ── Cloud Storage: Google Cloud Storage ──────────────────────────────────
    gcp_storage_bucket: str = ""
    gcp_storage_project_id: str = ""
    gcp_storage_prefix: str = "spotify-ai/"

    # ── Spotify OAuth ────────────────────────────────────────────────────────
    spotify_client_id: str = ""
    spotify_client_secret: str = ""
    spotify_redirect_uri: str = "http://localhost:8765/api/spotify/callback"

    # ── Spotify OAuth broker (Appwrite Function at auth.lunaclone.me) ─────────
    # When these are set the app reads its Spotify access token from the
    # Appwrite-hosted broker instead of running its own PKCE flow, and the
    # Spotify dashboard keeps a single redirect URI: <broker>/callback.
    spotify_broker_url: str = ""
    appwrite_endpoint: str = ""
    appwrite_project_id: str = ""
    appwrite_api_key: str = ""
    appwrite_database_id: str = "lunaclone"
    appwrite_tokens_collection_id: str = "spotify_tokens"

    @computed_field
    def spotify_broker_enabled(self) -> bool:
        """Return True when the Appwrite Spotify broker is fully configured."""
        return bool(
            self.spotify_broker_url
            and self.appwrite_endpoint
            and self.appwrite_project_id
            and self.appwrite_api_key
        )

    # ── Data Options ─────────────────────────────────────────────────────────
    data_anchor_date: Optional[date] = None

    # ── Session login (single owner, one long-lived signed cookie) ───────────
    # ``SESSION_SECRET`` is the HMAC key that signs the session cookie.  Leaving
    # it empty disables the gate entirely (the app behaves exactly as it did
    # before this feature existed), which is what local dev and the test suite
    # rely on.  Set it in every deployed environment.
    #
    # Two ways to end every session at once:
    #   1. Bump ``SESSION_TOKEN_VERSION`` — cheap, deliberate, reversible.
    #   2. Rotate ``SESSION_SECRET`` — the nuclear option: every issued cookie
    #      AND every in-flight login dies, because the key that verified them is
    #      gone.  Rotating it also means anyone mid-login has to start over.
    session_secret: str = ""
    #: The owner's login password.  A secret with no password (or PIN) means no
    #: login can succeed — the gate fails closed and the log says so.
    session_password: str = ""
    #: Optional fallback owner PIN (``OWNER_ACCESS_PIN``) accepted on /signin
    #: so the owner can unlock even if Spotify OAuth or /me is unavailable.
    owner_access_pin: str = ""
    #: Optional Spotify user ID allowlist (``OWNER_SPOTIFY_USER_ID``).  When
    #: set, Spotify OAuth rejects any other Spotify account before storing a
    #: token or issuing a session cookie.
    owner_spotify_user_id: str = ""
    #: Cookie lifetime in days.  Long by design and rolled forward on every
    #: authenticated request: "a session that's long, without logging out".
    session_ttl_days: int = 90
    #: Carried inside the signed payload and compared on every request.
    session_token_version: int = 1

    # ── Listening sessions (roadmap C-10) ─────────────────────────────────────
    #: A pause **longer than** this ends one listening session and starts the
    #: next (gaps-and-islands over ``listening_history``: see
    #: :data:`spotify_ai.db.queries.SESSION_ISLAND_CTES`).  The rule is strictly
    #: greater, so a pause of *exactly* this many minutes stays inside the
    #: session that is already running — the boundary
    #: ``tests/test_listening_sessions.py`` pins, and the reason this is stated
    #: in minutes rather than "about half an hour".
    #:
    #: 30 minutes is the documented default (``docs/sessions.md``).  This is the
    #: *deployment's* threshold; one request can ask for another with
    #: ``?gap_minutes=`` (5…240) on ``/api/insights/sessions``,
    #: ``/api/insights/session`` and ``/insights/session``.
    listening_session_gap_minutes: int = 30

    # ── API Security ─────────────────────────────────────────────────────────
    api_key: str = ""
    #: Per-minute budgets. A single owner clicking through the app's tabs fires
    #: several background reads per page (memory tabs, insights charts, player
    #: state); 60/min tripped 429s mid-session, so the defaults leave headroom
    #: while still bounding scripts and abuse.
    rate_limit_analytics: int = 300
    rate_limit_enrichment: int = 30
    rate_limit_chat: int = 60
    #: Login attempts per minute per client — small on purpose: the password is
    #: the only credential, so guessing must be expensive.
    rate_limit_login: int = 5
    #: Cloud Run (and any reverse proxy) replaces the socket peer with its own
    #: address, so without this every real client shares one bucket.  Off by
    #: default because a forwarded header is caller-supplied unless a trusted
    #: proxy overwrites it — set true only where the platform terminates TLS.
    rate_limit_trust_forwarded_headers: bool = False
    #: Cap on live (category, client) buckets; least-recently-used are evicted.
    rate_limit_max_buckets: int = 10_000

    # ── Enrichment: External API Keys ──────────────────────────────────────────
    # ``GENIUS_API_KEY`` used to be read here.  F-4 replaced the Genius scraper
    # (and its HTML regex) with LRCLIB, a genuinely key-less provider, so there
    # is no lyrics key to configure any more — see the lyrics block below.
    newsapi_api_key: str = ""

    # ── Lyrics pane (roadmap F-4) ──────────────────────────────────────────────
    # LRCLIB needs no key and no registration; what its terms require of a
    # client is a descriptive ``User-Agent`` ("your application's name, version,
    # and a link to its homepage or project page") and honouring ``Retry-After``
    # on a 429.  Both are implemented in :mod:`spotify_ai.lyrics.lrclib` and
    # asserted by tests; the four settings below are the knob per install.
    lyrics_provider_base_url: str = "https://lrclib.net"
    lyrics_user_agent: str = (
        "spotify-ai-analytics/1.0 (+https://github.com/hoffe/spotify-ai-analytics)"
    )
    #: The longest ``Retry-After`` this client will *sleep through*.  A longer
    #: one is recorded on the cache row and stated by the pane instead — a route
    #: serving a page must not hold a request for minutes on the provider's say.
    lyrics_max_retry_after_seconds: int = 60
    #: Spacing between two consecutive provider calls — the top of the 200-500 ms
    #: the provider's docs ask for, so a batch pass cannot look like a flood.
    lyrics_min_interval_seconds: float = 0.5
    lyrics_request_timeout_seconds: float = 15.0

    # ── Second genre source (roadmap F-13 / v2 P1-8) ───────────────────────────
    # Spotify's artist endpoint is the first genre source and its ceiling is
    # KI-011: 1,620 played artists whose Spotify genres came back empty.  The
    # second source fills that gap and labels every genre it produces.
    #
    #   SECOND_GENRE_SOURCE=off          the documented default: no calls at all
    #   SECOND_GENRE_SOURCE=musicbrainz  key-less; ≤1 request/second by its terms
    #   SECOND_GENRE_SOURCE=lastfm       needs LASTFM_API_KEY
    #   SECOND_GENRE_SOURCE=discogs      needs DISCOGS_TOKEN
    second_genre_source: str = "off"
    lastfm_api_key: str = ""
    discogs_token: str = ""
    #: MusicBrainz's terms require a descriptive User-Agent, not a credential.
    musicbrainz_user_agent: str = "spotify-ai/1.0 ( personal analytics )"
    #: Seconds between two calls to the second source (its published ceiling).
    second_genre_min_interval_seconds: float = 1.0
    #: How long a cached lookup — found *or* empty — is trusted before re-asking.
    second_genre_cache_ttl_days: int = 30
    #: Backoff before an artist whose lookup errored is retried.
    second_genre_error_backoff_seconds: int = 3600
    #: Only artists with at least this many plays are worth an external lookup.
    second_genre_min_plays: int = 5

    # ── Enrichment: Pipeline Settings ──────────────────────────────────────────
    enrichment_batch_size: int = 10
    enrichment_batch_delay: float = 1.0
    # LLM enrichment costs a call per track, so skip the one-play long tail and
    # spend the budget on music the listener actually returns to.
    enrichment_min_plays: int = 1

    # ── Background Scheduler (auto-run enrichment for new tracks) ──────────────
    enrichment_scheduler_enabled: bool = False
    enrichment_scheduler_interval_minutes: int = 360  # 6 hours
    enrichment_scheduler_mode: str = "vibe"
    enrichment_scheduler_limit: int = 50

    # ── Continuous learning loop ────────────────────────────────────────────
    # The learning scheduler runs five independent jobs on their own timers:
    # ingest (new plays/likes/library/genres), enrich (lyrics/vibe/audio),
    # taste (recompute the taste model), snapshots (period rollups + drift).
    learning_scheduler_enabled: bool = False
    learning_tick_seconds: int = 300
    learning_ingest_interval_seconds: int = 900
    learning_enrich_interval_minutes: int = 360
    learning_taste_interval_minutes: int = 1440
    learning_snapshot_interval_minutes: int = 10080
    taste_lookback_days: int = 730
    taste_half_life_days: int = 180

    # ── Weekly digest delivery (roadmap G-4) ────────────────────────────────
    # The digest is *produced* and *read in the app* unconditionally; this block
    # only decides the second half — the channel the owner reads.  Roadmap
    # decision 3 ("Email, Telegram, or in-app only?") is still open, so the
    # default is ``"none"``: the job records the digest and states, in the row
    # itself, that the owner's channel is undecided.  It never pretends to have
    # delivered something it did not send.
    #
    #   DIGEST_CHANNEL=none      produce + persist only (the documented default)
    #   DIGEST_CHANNEL=telegram  POST to the Telegram Bot API (cheapest to wire)
    #   DIGEST_CHANNEL=webhook   POST JSON to DIGEST_WEBHOOK_URL
    digest_channel: str = "none"
    digest_telegram_bot_token: str = ""
    digest_telegram_chat_id: str = ""
    digest_webhook_url: str = ""
    #: Days the digest window covers, counted back from the newest play.
    digest_window_days: int = 7
    #: Seconds one delivery attempt may take before it is recorded as failed.
    digest_delivery_timeout_seconds: float = 10.0

    # ── Discover Daily (roadmap G-1) ────────────────────────────────────────
    # Today's list is *produced* and *recorded* unconditionally; the daily
    # schedule is declared in ``deploy/gcp/jobs.sh`` and the row it writes is
    # what the app reads back.  These settings are the list's own numbers, so
    # changing the shape of the daily list is one edit here rather than a
    # constant buried in the job.
    #: Days of recent listening the list is built from, counted back from the
    #: newest play (KI-006: the dataset can lag the clock, so the window is
    #: anchored on the data rather than on wall-clock "now").
    discover_window_days: int = 14
    #: How many tracks today's list holds (the job clamps it to its own bounds).
    discover_list_length: int = 20
    #: E-8's two controls for this list.  ``None`` means "let E-8 resolve it":
    #: the stored taste profile's ``novelty_preference`` supplies the novelty
    #: default — which is how that field finally gets used — and diversity falls
    #: back to E-8's ``DEFAULT_DIVERSITY``.
    discover_novelty: float | None = None
    discover_diversity: float | None = None

    # ── Cost guardrails (roadmap H-8) ───────────────────────────────────────
    # The monthly budget the 50/80/100 % alerts measure against, and the point
    # the spend brake closes at.  The app's floor is the Cloud SQL line
    # (~$30-40/month at list price) and the trial credit is what has been
    # paying it, so a budget of $50 makes the first alert fire in a *normal*
    # month instead of only after a disaster.  Read-only: nothing here contacts
    # a billing API — the numbers are list prices plus what ``learning_runs``
    # recorded, and ``docs/deployment-status.md`` states both.
    monthly_budget_usd: float = 50.0
    #: Whether the scheduled LLM jobs refuse to start once the budget is spent.
    #: Off is a deliberate choice somebody makes, not a silent default.
    cost_brake_enabled: bool = True

    # ── Scraper / RSS Configuration ───────────────────────────────────────────────
    # Pitchfork retired /rss/reviews/albums/ (404); the news feed is live.
    scraper_pitchfork_feed_url: str = "https://pitchfork.com/feed/feed-news/rss"
    scraper_podcast_feed_urls: str = ""  # comma-separated RSS feed URLs
    scraper_trap_radio_url: str = ""
    #: The one external source that matches this library at scale (roadmap F-12):
    #: Spotify's monthly-listener artist chart as published in plain HTML by
    #: kworb.net.  Every stored row carries the artist's own page URL as its
    #: provenance, and a row is only stored for an artist the library holds.
    scraper_spotify_listeners_url: str = "https://kworb.net/spotify/listeners.html"
    scraper_batch_size: int = 10
    scraper_days_lookback: int = 90

    # ── Computed: Resolved cloud storage provider ────────────────────────────

    @computed_field
    def resolved_storage_provider(self) -> str:
        """Return the effective cloud storage provider.

        Falls back to ``cloud_provider`` when ``cloud_storage_provider`` is
        empty, allowing most deployments to set a single env var.
        """
        return self.cloud_storage_provider or self.cloud_provider

    # ── Database connection string helpers ──────────────────────────────────

    def get_db_config(self) -> dict[str, Any]:
        """Return the active database connection config for the current provider.

        Returns a dict with ``host``, ``port``, ``database``, ``username``,
        ``password``, and provider-specific extras.

        Raises:
            ValueError: When *cloud_provider* is unrecognised.
        """
        provider = self.cloud_provider
        if provider == "aws":
            return {
                "host": self.rds_host,
                "port": self.rds_port,
                "database": self.rds_db,
                "username": self.rds_user,
                "password": self.rds_password,
                "region": self.rds_region,
            }
        if provider == "oracle":
            return {
                "host": self.oracle_host,
                "port": self.oracle_port,
                "database": self.oracle_db,
                "username": self.oracle_user,
                "password": self.oracle_password,
                "service_name": self.oracle_service_name,
                "region": self.oracle_region,
            }
        if provider == "alibaba":
            return {
                "host": self.alibaba_host,
                "port": self.alibaba_port,
                "database": self.alibaba_db,
                "username": self.alibaba_user,
                "password": self.alibaba_password,
                "region": self.alibaba_region,
            }
        if provider == "azure":
            return {
                "host": self.azure_host,
                "port": self.azure_port,
                "database": self.azure_db,
                "username": self.azure_user,
                "password": self.azure_password,
                "region": self.azure_region,
            }
        if provider == "google":
            return {
                "host": self.gcp_host,
                "port": self.gcp_port,
                "database": self.gcp_db,
                "username": self.gcp_user,
                "password": self.gcp_password,
                "project_id": self.gcp_project_id,
                "region": self.gcp_region,
            }
        raise ValueError(f"Unsupported cloud_provider: {provider!r}")

    # ── Data anchor: what "recent" means (roadmap A-7 / KI-006) ─────────────

    def effective_data_anchor_date(self) -> Optional[date]:
        """The date every trailing window should be measured back from.

        ``DATA_ANCHOR_DATE`` when it is set, otherwise the newest play in the
        database.  ``None`` means "nothing to pin", and the trailing-window
        queries' own ``COALESCE(:data_anchor, (SELECT MAX(anchor_play.ts) …))``
        fallback then answers from the data — the property this item asks for
        is that a relative window ("this month", "the last 30 days") is measured
        against the dataset, never against the wall clock (KI-006).

        Deliberately lazy: constructing ``Settings`` never opens a connection,
        so an unreachable database degrades to the SQL fallback instead of
        failing the boot, and the test suite stays offline.  Derivation is
        memoised per DSN by :func:`_derived_anchor_cached`.
        """
        if self.data_anchor_date is not None:
            return self.data_anchor_date
        return _derived_anchor_cached(sync_dsn_for(self))

    def get_llm_config(self, rail: str = "chat") -> dict[str, Any]:
        """Return the LLM config for a named rail.

        Args:
            rail: ``chat`` (interactive model), ``fallback`` (chat failover) or
                ``background`` (learning/enrichment rail).

        Returns:
            A dict with provider name and provider-specific fields.
        """
        if rail == "fallback":
            return {
                "provider": self.llm_fallback_provider,
                "endpoint": self.llm_fallback_endpoint,
                "api_key": self.llm_fallback_api_key,
                "model_id": self.llm_fallback_model,
                "headers": self._parse_headers(self.llm_fallback_headers),
            }
        if rail == "background":
            return {
                "provider": self.llm_background_provider,
                "endpoint": self.llm_background_endpoint,
                "api_key": self.llm_background_api_key,
                "model_id": self.llm_background_model,
                "headers": self._parse_headers(self.llm_background_headers),
            }

        provider = self.llm_provider
        if provider == "proxy":
            return {
                "endpoint": self.proxy_endpoint,
                "token": self.proxy_token,
                "model": self.proxy_model,
            }
        if provider == "bedrock":
            return {
                "model_id": self.bedrock_claude_model_id,
                "fallback_model_id": self.bedrock_fallback_model_id,
                "region": self.bedrock_region,
            }
        if provider == "oracle_genai":
            return {
                "endpoint": self.oci_genai_endpoint,
                "compartment_id": self.oci_genai_compartment_id,
                "model_id": self.oci_genai_model_id,
            }
        if provider == "alibaba_tongyi":
            return {
                "api_key": self.alibaba_genai_api_key,
                "endpoint": self.alibaba_genai_endpoint,
                "model_id": self.alibaba_genai_model_id,
            }
        if provider == "azure_openai":
            return {
                "endpoint": self.azure_openai_endpoint,
                "api_key": self.azure_openai_api_key,
                "deployment_name": self.azure_openai_deployment_name,
                "api_version": self.azure_openai_api_version,
            }
        if provider == "google_vertexai":
            return {
                "project_id": self.gcp_vertexai_project_id,
                "location": self.gcp_vertexai_location,
                "model_id": self.gcp_vertexai_model_id,
            }
        if provider == "google_genai":
            return {
                "project_id": self.gcp_vertexai_project_id,
                "location": self.gcp_genai_location or self.gcp_vertexai_location,
                "model_id": self.gcp_vertexai_model_id,
            }
        if provider in ("openai_compatible", "litellm", "opencode_go", "openai"):
            return {
                "endpoint": self.llm_endpoint or self.llm_background_endpoint,
                "api_key": self.llm_api_key or self.llm_background_api_key,
                "model_id": self.llm_model or self.llm_background_model,
                "base_url": self.llm_resolved_base_url,
                "model": self.llm_model,
                "extra_headers": dict(self.llm_extra_headers),
                "label": "litellm",
                "fallback_base_url": self.llm_resolved_fallback_base_url,
                "fallback_api_key": self.llm_fallback_api_key,
                "fallback_model": self.llm_fallback_model,
                "fallback_extra_headers": dict(self.llm_fallback_extra_headers),
                "fallback_label": "opencode-go",
            }
        raise ValueError(f"Unsupported llm_provider: {provider!r}")

    def has_fallback_rail(self) -> bool:
        """Return True when a chat failover endpoint is configured."""
        return bool(self.llm_fallback_endpoint and self.llm_fallback_model)

    def get_rail_config(self, rail: str) -> dict[str, Any]:
        """Return the provider config for a rail, keyed for the client factory.

        Unlike :meth:`get_llm_config`, this always returns the raw
        ``endpoint``/``api_key``/``model_id`` triple so a caller can build a
        client for any rail without depending on the primary provider.
        """
        config = self.get_llm_config(rail)
        if rail == "chat":
            config.setdefault(
                "model_id", config.get("model") or config.get("deployment_name", "")
            )
            config.setdefault("endpoint", config.get("endpoint", ""))
            config.setdefault(
                "api_key", config.get("token") or config.get("api_key", "")
            )
        return config

    def get_storage_config(self) -> dict[str, Any]:
        """Return the active cloud storage config for the resolved provider."""
        provider = self.resolved_storage_provider
        if provider == "aws":
            return {
                "bucket_name": self.s3_bucket,
                "region": self.s3_region,
                "prefix": self.s3_prefix,
            }
        if provider == "oracle":
            return {
                "namespace": self.oracle_namespace,
                "bucket_name": self.oracle_bucket,
                "region": self.oracle_storage_region,
                "prefix": self.oracle_storage_prefix,
            }
        if provider == "alibaba":
            return {
                "bucket_name": self.alibaba_oss_bucket,
                "region": self.alibaba_oss_region,
                "endpoint": self.alibaba_oss_endpoint,
                "prefix": self.alibaba_oss_prefix,
                "access_key_id": self.alibaba_access_key_id,
                "access_key_secret": self.alibaba_access_key_secret,
            }
        if provider == "azure":
            return {
                "account_name": self.azure_storage_account,
                "container_name": self.azure_container_name,
                "account_key": self.azure_storage_key,
                "prefix": self.azure_storage_prefix,
            }
        if provider == "google":
            return {
                "bucket_name": self.gcp_storage_bucket,
                "project_id": self.gcp_storage_project_id,
                "prefix": self.gcp_storage_prefix,
            }
        raise ValueError(f"Unsupported cloud storage provider: {provider!r}")


#: Env vars owned by the local ``.env`` that must beat stale shell-exported
#: values (for example agent-shell ``LLM_MODEL`` or ``GCP_PASSWORD`` overrides).
DOTENV_OVERRIDE_KEYS: tuple[str, ...] = (
    "GCP_PASSWORD",
    "LLM_PROVIDER",
    "LLM_ENDPOINT",
    "LLM_BASE_URL",
    "LLM_MODEL",
    "LLM_API_KEY",
    "LLM_FALLBACK_PROVIDER",
    "LLM_FALLBACK_ENDPOINT",
    "LLM_FALLBACK_BASE_URL",
    "LLM_FALLBACK_MODEL",
    "LLM_FALLBACK_API_KEY",
    "LLM_BACKGROUND_PROVIDER",
    "LLM_BACKGROUND_ENDPOINT",
    "LLM_BACKGROUND_MODEL",
    "LLM_BACKGROUND_API_KEY",
    "HINDSIGHT_URL",
    "HINDSIGHT_BANK",
    "HINDSIGHT_RECALL_WAIT_SECONDS",
    "HINDSIGHT_RECALL_QUERY_MAX_CHARS",
    # Provider keys/endpoints shared with the Hermes agent environment.
    "OPENCODE_GO_API_KEY",
    "OPENCODE_API_KEY",
    "LITELLM_API_KEY",
    "NINEROUTER_KEY",
    "NINEROUTER_API_KEY",
    "HERMES_API_SERVER_KEY",
    "API_SERVER_KEY",
    "DEEPSEEK_API_KEY",
    "OPENAI_API_KEY",
    "OPENCODE_ZEN_API_KEY",
    "OPENROUTER_API_KEY",
    "ANTHROPIC_API_KEY",
    "XAI_API_KEY",
    "OPENROUTER_BASE_URL",
    "OPENCODE_GO_BASE_URL",
    "DEEPSEEK_BASE_URL",
    "NINEROUTER_URL",
    "HERMES_URL",
    "HERMES_BASE_URL",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "VERTEX_CREDENTIALS_PATH",
    "GCP_VERTEXAI_PROJECT_ID",
    "GCP_VERTEXAI_LOCATION",
    "GCP_GENAI_LOCATION",
    "GCP_VERTEXAI_MODEL_ID",
    "LLM_HEADERS",
    "LLM_SESSION_ID",
)


def apply_dotenv_precedence(
    env_path: str | Path = ".env",
    keys: tuple[str, ...] | None = None,
) -> list[str]:
    """Pin app-owned keys from ``.env`` over inherited shell environment vars.

    Skipped under pytest (``PYTEST_CURRENT_TEST``) so test ``monkeypatch.setenv``
    and offline defaults remain authoritative, and opt-outable via
    ``SPOTIFY_DOTENV_WINS=0``.  Returns the names of keys updated (never values).
    """
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return []
    if os.environ.get("SPOTIFY_DOTENV_WINS", "1") == "0":
        return []

    path = Path(env_path)
    if not path.is_file():
        return []

    target_keys = set(keys or DOTENV_OVERRIDE_KEYS)
    applied: list[str] = []
    try:
        raw_lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []

    for line in raw_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[7:].strip()
        if "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        if key not in target_keys:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        os.environ[key] = value
        applied.append(key)
    return applied
