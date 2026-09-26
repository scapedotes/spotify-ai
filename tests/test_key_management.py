import unittest
import time
from src.spotify_ai.core.key_management import (
    DummyKeyProvider,
    KeyPool,
    NoAvailableKeysError,
)


class TestKeyManagement(unittest.TestCase):
    def test_dummy_key_provider_get_key(self):
        provider = DummyKeyProvider("TestProvider", ["key1", "key2"])
        self.assertEqual(provider.get_key(), "key1")
        # Should still return key1 as no usage recorded yet to trigger rotation
        self.assertEqual(provider.get_key(), "key1")

    def test_dummy_key_provider_record_usage_and_rate_limit(self):
        provider = DummyKeyProvider(
            "TestProvider", ["key1"], rate_limit_window=1, rate_limit_threshold=2
        )
        key = provider.get_key()
        self.assertEqual(key, "key1")

        provider.record_usage(key)
        self.assertFalse(provider.is_key_rate_limited(key))

        provider.record_usage(key)
        self.assertTrue(provider.is_key_rate_limited(key))

        # After rate limit, get_key should not return the key
        with self.assertRaises(NoAvailableKeysError):
            provider.get_key()

        time.sleep(1.1)  # Wait for rate limit window to pass
        self.assertFalse(provider.is_key_rate_limited(key))
        self.assertEqual(provider.get_key(), "key1")

    def test_dummy_key_provider_penalize_key(self):
        provider = DummyKeyProvider("TestProvider", ["key1"])
        provider.penalize_key("key1", duration=1)
        self.assertTrue(provider.is_key_rate_limited("key1"))
        time.sleep(1.1)
        self.assertFalse(provider.is_key_rate_limited("key1"))

    def test_key_pool_single_provider(self):
        provider = DummyKeyProvider("ProviderA", ["keyA1", "keyA2"])
        key_pool = KeyPool([provider])

        key, p = key_pool.get_key()
        self.assertEqual(key, "keyA1")
        self.assertEqual(p.name, "ProviderA")

        key_pool.record_usage(key, p)

        # With only one provider, it will keep returning the same key until rate-limited
        key, p = key_pool.get_key()
        self.assertEqual(key, "keyA1")

    def test_key_pool_multiple_providers_rotation(self):
        # One key each: the point of this test is pool rotation and the
        # exhausted-pool error, and a spare key on provider1 would legitimately
        # be returned instead of raising.
        provider1 = DummyKeyProvider(
            "Provider1", ["key1A"], rate_limit_window=1, rate_limit_threshold=1
        )
        provider2 = DummyKeyProvider(
            "Provider2", ["key2A"], rate_limit_window=1, rate_limit_threshold=1
        )
        key_pool = KeyPool([provider1, provider2])

        # First call should get from provider1
        key, p = key_pool.get_key()
        self.assertEqual(key, "key1A")
        self.assertEqual(p.name, "Provider1")
        key_pool.record_usage(key, p)  # This will rate limit key1A

        # Second call should rotate to provider2
        key, p = key_pool.get_key()
        self.assertEqual(key, "key2A")
        self.assertEqual(p.name, "Provider2")
        key_pool.record_usage(key, p)  # This will rate limit key2A

        # Now provider1's key1A is rate-limited, and provider2's key2A is rate-limited
        # The pool should try provider1 again, find key1A rate-limited, then try provider2, find key2A rate-limited,
        # and then raise NoAvailableKeysError because both providers have no available keys.
        with self.assertRaises(NoAvailableKeysError):
            key_pool.get_key()

        # Wait for provider1's key to become available
        time.sleep(provider1.rate_limit_window + 0.1)

        key, p = key_pool.get_key()
        self.assertEqual(key, "key1A")
        self.assertEqual(p.name, "Provider1")

    def test_key_pool_penalize_key(self):
        provider = DummyKeyProvider("ProviderX", ["keyX1"])
        key_pool = KeyPool([provider])

        key, p = key_pool.get_key()
        self.assertEqual(key, "keyX1")

        key_pool.penalize_key(key, p, duration=1)
        self.assertTrue(p.is_key_rate_limited(key))

        with self.assertRaises(NoAvailableKeysError):
            key_pool.get_key()

        time.sleep(1.1)
        self.assertFalse(p.is_key_rate_limited(key))
        key, p = key_pool.get_key()
        self.assertEqual(key, "keyX1")

    def test_key_pool_no_providers_init(self):
        with self.assertRaises(ValueError):
            KeyPool([])


if __name__ == "__main__":
    unittest.main()


class TestNoSelfDeadlock(unittest.TestCase):
    """Regression tests for the reentrant-lock deadlock.

    ``get_key`` calls ``is_key_rate_limited`` and ``record_usage`` calls
    ``penalize_key`` while holding the provider lock.  With a plain
    ``threading.Lock`` both paths blocked forever, which hung the whole test
    suite on the first call.
    """

    def test_get_key_returns_while_a_key_is_rate_limited(self):
        provider = DummyKeyProvider("Provider", ["key1", "key2"])
        provider.penalize_key("key1", duration=30)
        # Must not block: key1 is skipped and key2 comes back instead.
        self.assertEqual(provider.get_key(), "key2")

    def test_record_usage_can_cross_the_threshold(self):
        provider = DummyKeyProvider("Provider", ["key1"], rate_limit_threshold=2)
        provider.record_usage("key1")
        provider.record_usage("key1")  # penalises internally, under the lock
        self.assertTrue(provider.is_key_rate_limited("key1"))

    def test_get_key_raises_when_every_key_is_penalised(self):
        provider = DummyKeyProvider("Provider", ["key1", "key2"])
        provider.penalize_key("key1", duration=30)
        provider.penalize_key("key2", duration=30)
        with self.assertRaises(NoAvailableKeysError):
            provider.get_key()
