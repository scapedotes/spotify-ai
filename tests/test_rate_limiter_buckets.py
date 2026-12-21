"""Tests for rate-limit bucket identity — the KI-007 / KI-008 contract (P0-7).

The limiter used to key one bucket per client address and retune that bucket's
capacity/refill on every request, so a client's chat traffic and its analytics
traffic shared a single budget, and the limit in force was whatever the *last*
request asked for.  Behind Cloud Run it got worse: the socket peer is the Google
front end for every caller, so "per client" collapsed to one global bucket.

These tests pin the three properties that fix it:

* a budget belongs to a **(category, client)** pair — independent per category,
  independent per client;
* the client is the forwarded address **only** when a trusted proxy is declared
  in front of the app, and the leftmost forwarded entry is the one used;
* the bucket map is bounded, so a caller cannot grow it without limit.
"""

from collections import OrderedDict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from spotify_ai.api.security import (
    CATEGORY_ANALYTICS,
    CATEGORY_CHAT,
    CATEGORY_ENRICHMENT,
    AuthRateLimitMiddleware,
    BucketStore,
    TokenBucket,
    _client_key,
    _resolve_category,
    _resolve_limit,
)
from spotify_ai.config.settings import Settings

CHAT_PATH = "/api/chat/query"
ENRICH_PATH = "/api/enrich/status"
CULTURAL_PATH = "/api/cultural/references"
ANALYTICS_PATH = "/api/system/status"


def _scope(client=("198.51.100.9", 41234), headers=None):
    """A minimal ASGI scope for :class:`Request` unit tests."""
    raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    return {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": CHAT_PATH,
        "raw_path": CHAT_PATH.encode(),
        "query_string": b"",
        "headers": raw,
        "client": client,
        "server": ("testserver", 80),
    }


def _request(client=("198.51.100.9", 41234), headers=None):
    return Request(_scope(client=client, headers=headers))


async def _noop_app(scope, receive, send):  # pragma: no cover - never called
    """Placeholder ASGI app: these tests inspect the middleware, not a response."""
    return None


def _app(settings: Settings) -> TestClient:
    """A throwaway app whose three routes sit in the three categories."""
    app = FastAPI()

    @app.get(CHAT_PATH)
    def chat():
        return {"ok": "chat"}

    @app.get(ENRICH_PATH)
    def enrich():
        return {"ok": "enrich"}

    @app.get(CULTURAL_PATH)
    def cultural():
        return {"ok": "cultural"}

    @app.get(ANALYTICS_PATH)
    def analytics():
        return {"ok": "analytics"}

    app.add_middleware(AuthRateLimitMiddleware, settings=settings)
    return TestClient(app)


# =========================================================================
# Category resolution
# =========================================================================


class TestCategoryResolution:
    def test_each_surface_lands_in_its_own_category(self):
        assert _resolve_category(CHAT_PATH) == CATEGORY_CHAT
        assert _resolve_category(ENRICH_PATH) == CATEGORY_ENRICHMENT
        assert _resolve_category(CULTURAL_PATH) == CATEGORY_ENRICHMENT
        assert _resolve_category(ANALYTICS_PATH) == CATEGORY_ANALYTICS

    def test_limit_follows_the_category_not_the_path(self):
        settings = Settings(
            rate_limit_analytics=60, rate_limit_enrichment=10, rate_limit_chat=30
        )
        assert _resolve_limit(CHAT_PATH, settings) == 30
        assert _resolve_limit(ENRICH_PATH, settings) == 10
        assert _resolve_limit(ANALYTICS_PATH, settings) == 60
        # Two paths in one category share the budget by definition.
        assert _resolve_limit(CULTURAL_PATH, settings) == _resolve_limit(
            "/api/enrich/status", settings
        )


# =========================================================================
# Independence of budgets
# =========================================================================


class TestBudgetsAreIndependent:
    def test_exhausting_one_category_leaves_the_others_alone(self):
        """KI-007: the old shared bucket retuned its capacity per request."""
        client = _app(
            Settings(
                rate_limit_analytics=1000, rate_limit_enrichment=1000, rate_limit_chat=2
            )
        )

        assert client.get(CHAT_PATH).status_code == 200
        assert client.get(CHAT_PATH).status_code == 200
        chat_denied = client.get(CHAT_PATH)
        assert chat_denied.status_code == 429
        assert chat_denied.headers["X-RateLimit-Category"] == CATEGORY_CHAT
        assert chat_denied.headers["X-RateLimit-Limit"] == "2"

        # The same client's analytics and enrichment budgets are untouched —
        # and each advertises its *own* limit, which the shared bucket could not.
        for path, limit, category in (
            (ANALYTICS_PATH, "1000", CATEGORY_ANALYTICS),
            (ENRICH_PATH, "1000", CATEGORY_ENRICHMENT),
        ):
            response = client.get(path)
            assert response.status_code == 200
            assert response.headers["X-RateLimit-Category"] == category
            assert response.headers["X-RateLimit-Limit"] == limit

        # And the retuned bucket did not hand the chat category back a token.
        assert client.get(CHAT_PATH).status_code == 429

    def test_two_surfaces_in_one_category_share_their_budget(self):
        client = _app(
            Settings(rate_limit_enrichment=1, rate_limit_chat=5, rate_limit_analytics=5)
        )
        assert client.get(ENRICH_PATH).status_code == 200
        # /api/cultural/* is the same category, so it must be refused now.
        assert client.get(CULTURAL_PATH).status_code == 429

    def test_two_clients_have_independent_budgets(self):
        store = BucketStore(max_entries=100)
        alice = store.get((CATEGORY_CHAT, "203.0.113.10"), 1)
        bob = store.get((CATEGORY_CHAT, "203.0.113.11"), 1)

        assert alice.consume() is True
        assert alice.consume() is False
        assert bob.consume() is True  # Bob's budget is his own
        assert len(store) == 2


# =========================================================================
# Client resolution (KI-008)
# =========================================================================


class TestClientResolution:
    def test_socket_peer_is_used_when_forwarded_headers_are_not_trusted(self):
        request = _request(
            client=("10.0.0.1", 5000),
            headers={"X-Forwarded-For": "203.0.113.7, 10.0.0.1"},
        )
        # A caller-supplied header must not mint a fresh budget per request.
        assert _client_key(request, trust_forwarded_headers=False) == "10.0.0.1"

    def test_leftmost_forwarded_entry_is_used_when_trusted(self):
        request = _request(
            client=("10.0.0.1", 5000),
            headers={"X-Forwarded-For": "203.0.113.7, 10.0.0.1"},
        )
        assert _client_key(request, trust_forwarded_headers=True) == "203.0.113.7"

    def test_x_real_ip_is_the_fallback_when_trusted(self):
        request = _request(
            client=("10.0.0.1", 5000), headers={"X-Real-IP": "203.0.113.8"}
        )
        assert _client_key(request, trust_forwarded_headers=True) == "203.0.113.8"
        assert _client_key(request, trust_forwarded_headers=False) == "10.0.0.1"

    def test_empty_and_blank_forwarded_headers_fall_back(self):
        for headers in ({}, {"X-Forwarded-For": ""}, {"X-Forwarded-For": " ,  "}):
            request = _request(client=("10.0.0.1", 5000), headers=headers)
            assert _client_key(request, trust_forwarded_headers=True) == "10.0.0.1"

    def test_missing_client_does_not_crash_and_does_not_merge(self):
        assert _client_key(_request(client=None), False) == "unknown"

    def test_trusted_mode_separates_clients_behind_one_proxy(self):
        """The KI-008 symptom: one global bucket in the cloud."""
        client = _app(
            Settings(
                rate_limit_chat=1,
                rate_limit_analytics=5,
                rate_limit_enrichment=5,
                rate_limit_trust_forwarded_headers=True,
            )
        )
        alice = {"X-Forwarded-For": "203.0.113.10"}
        bob = {"X-Forwarded-For": "203.0.113.11"}

        assert client.get(CHAT_PATH, headers=alice).status_code == 200
        assert client.get(CHAT_PATH, headers=alice).status_code == 429
        assert client.get(CHAT_PATH, headers=bob).status_code == 200

    def test_untrusted_mode_collapses_forwarded_clients_by_design(self):
        client = _app(
            Settings(
                rate_limit_chat=1,
                rate_limit_analytics=5,
                rate_limit_enrichment=5,
                rate_limit_trust_forwarded_headers=False,
            )
        )
        assert (
            client.get(
                CHAT_PATH, headers={"X-Forwarded-For": "203.0.113.10"}
            ).status_code
            == 200
        )
        assert (
            client.get(
                CHAT_PATH, headers={"X-Forwarded-For": "203.0.113.11"}
            ).status_code
            == 429
        )


# =========================================================================
# Bounded bucket map
# =========================================================================


class TestBucketStoreIsBounded:
    def test_map_never_exceeds_its_cap(self):
        store = BucketStore(max_entries=3)
        for index in range(50):
            store.get((CATEGORY_ANALYTICS, f"198.51.100.{index}"), 60)

        assert len(store) == 3
        assert store.evictions == 47
        assert (CATEGORY_ANALYTICS, "198.51.100.0") not in store
        assert (CATEGORY_ANALYTICS, "198.51.100.49") in store

    def test_recently_used_keys_survive(self):
        store = BucketStore(max_entries=2)
        store.get((CATEGORY_CHAT, "a"), 30)
        store.get((CATEGORY_CHAT, "b"), 30)
        store.get((CATEGORY_CHAT, "a"), 30)  # 'a' becomes most recent
        store.get((CATEGORY_CHAT, "c"), 30)  # evicts 'b'

        assert (CATEGORY_CHAT, "a") in store
        assert (CATEGORY_CHAT, "b") not in store
        assert (CATEGORY_CHAT, "c") in store

    def test_a_tiny_cap_is_still_a_cap(self):
        store = BucketStore(max_entries=0)
        store.get((CATEGORY_CHAT, "a"), 30)
        store.get((CATEGORY_CHAT, "b"), 30)
        assert len(store) == 1

    def test_same_key_returns_the_same_bucket(self):
        store = BucketStore(max_entries=10)
        first = store.get((CATEGORY_CHAT, "a"), 30)
        second = store.get((CATEGORY_CHAT, "a"), 30)
        assert first is second

    def test_retuning_a_key_does_not_cross_categories(self):
        store = BucketStore(max_entries=10)
        chat = store.get((CATEGORY_CHAT, "a"), 2)
        analytics = store.get((CATEGORY_ANALYTICS, "a"), 60)
        assert chat.capacity == 2
        assert analytics.capacity == 60

    def test_middleware_reports_how_many_buckets_it_holds(self):
        middleware = AuthRateLimitMiddleware(
            _noop_app, settings=Settings(rate_limit_max_buckets=7)
        )
        assert middleware.tracked_buckets == 0
        assert middleware._buckets._max_entries == 7


# =========================================================================
# Retry-After reflects the real refill rate
# =========================================================================


class TestRetryAfter:
    def test_empty_bucket_reports_seconds_to_the_next_token(self):
        bucket = TokenBucket(capacity=1, refill_rate=1.0)
        assert bucket.consume() is True
        assert bucket.retry_after == 1

    def test_slow_refill_reports_a_longer_wait_than_fast_refill(self):
        slow = TokenBucket(capacity=1, refill_rate=1.0 / 60.0)  # 1/min
        fast = TokenBucket(capacity=1, refill_rate=30.0 / 60.0)  # 30/min
        for bucket in (slow, fast):
            bucket.consume()
        assert slow.retry_after == 60
        assert fast.retry_after == 2
        assert slow.retry_after > fast.retry_after

    def test_retry_after_is_never_zero(self):
        bucket = TokenBucket(capacity=1, refill_rate=0.0)
        bucket.consume()
        assert bucket.retry_after == 1

    def test_429_says_when_to_come_back(self):
        client = _app(
            Settings(rate_limit_chat=1, rate_limit_analytics=5, rate_limit_enrichment=5)
        )
        client.get(CHAT_PATH)
        denied = client.get(CHAT_PATH)
        assert denied.status_code == 429
        assert int(denied.headers["Retry-After"]) >= 1


# =========================================================================
# Settings defaults
# =========================================================================


class TestRateLimitSettings:
    def test_forwarded_headers_are_not_trusted_by_default(self):
        assert Settings().rate_limit_trust_forwarded_headers is False

    def test_bucket_map_is_capped_by_default(self):
        assert Settings().rate_limit_max_buckets == 10_000

    def test_trusted_proxy_is_opt_in_by_environment(self, monkeypatch):
        monkeypatch.setenv("RATE_LIMIT_TRUST_FORWARDED_HEADERS", "true")
        assert Settings().rate_limit_trust_forwarded_headers is True


def test_bucket_store_uses_an_ordered_map():
    """Ordering is what makes LRU eviction possible; do not swap it for a dict."""
    store = BucketStore(max_entries=2)
    store.get((CATEGORY_CHAT, "a"), 1)
    assert isinstance(store._buckets, OrderedDict)


def test_middleware_dispatch_still_returns_the_response_headers():
    client = _app(
        Settings(rate_limit_chat=3, rate_limit_analytics=4, rate_limit_enrichment=5)
    )
    response = client.get(ANALYTICS_PATH)
    assert response.status_code == 200
    assert response.headers["X-RateLimit-Limit"] == "4"
    assert response.headers["X-RateLimit-Remaining"] == "3"
    assert response.headers["X-RateLimit-Category"] == CATEGORY_ANALYTICS


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-v"]))
