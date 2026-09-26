from abc import ABC, abstractmethod
from collections import deque
import time
import threading


class KeyProvider(ABC):
    """Abstract base class for a key provider."""

    @abstractmethod
    def get_key(self) -> str:
        """Returns an API key from the provider."""
        pass

    @abstractmethod
    def record_usage(self, key: str, cost: float = 1.0):
        """Records usage for a given key."""
        pass

    @abstractmethod
    def is_key_rate_limited(self, key: str) -> bool:
        """Checks if a key is currently rate-limited."""
        pass

    @abstractmethod
    def penalize_key(self, key: str, duration: int = 60):
        """Temporarily penalizes a key, marking it as rate-limited."""
        pass


class DummyKeyProvider(KeyProvider):
    """A dummy key provider for demonstration purposes."""

    def __init__(
        self,
        name: str,
        keys: list[str],
        rate_limit_window: int = 60,
        rate_limit_threshold: int = 5,
    ):
        self.name = name
        self.keys = deque(keys)
        self.key_usage = {key: [] for key in keys}  # Stores (timestamp, cost)
        self.rate_limited_keys = {}  # key: unblock_timestamp
        self.rate_limit_window = rate_limit_window
        self.rate_limit_threshold = rate_limit_threshold
        # Reentrant on purpose: get_key() consults is_key_rate_limited() and
        # record_usage() penalises through penalize_key(), both of which take
        # this same lock.  A plain Lock deadlocks the caller on the first call.
        self._lock = threading.RLock()

    def get_key(self) -> str:
        with self._lock:
            initial_keys_len = len(self.keys)
            if initial_keys_len == 0:
                raise NoAvailableKeysError(
                    f"No keys available for provider {self.name}"
                )

            for _ in range(initial_keys_len):
                key = self.keys[0]
                if self.is_key_rate_limited(key):
                    self.keys.rotate(-1)  # Rotate to try next key
                    continue
                return key
            raise NoAvailableKeysError(
                f"All keys for provider {self.name} are currently rate-limited."
            )

    def record_usage(self, key: str, cost: float = 1.0):
        with self._lock:
            if key not in self.key_usage:
                # This should ideally not happen if get_key is always used
                self.key_usage[key] = []
            self.key_usage[key].append((time.time(), cost))
            self._clean_old_usage(key)

            current_usage_count = len(self.key_usage[key])
            if current_usage_count >= self.rate_limit_threshold:
                self.penalize_key(key, duration=self.rate_limit_window)
                print(
                    f"Provider {self.name}: Key {key} hit rate limit, penalizing for {self.rate_limit_window}s."
                )

    def is_key_rate_limited(self, key: str) -> bool:
        # Safe to call while already holding the lock: it is reentrant, and
        # get_key() does exactly that.
        with self._lock:
            if key in self.rate_limited_keys:
                unblock_time = self.rate_limited_keys[key]
                if time.time() < unblock_time:
                    return True
                else:
                    del self.rate_limited_keys[key]  # Key is no longer rate-limited
            return False

    def penalize_key(self, key: str, duration: int = 60):
        with self._lock:
            self.rate_limited_keys[key] = time.time() + duration

    def _clean_old_usage(self, key: str):
        current_time = time.time()
        self.key_usage[key] = [
            (t, c)
            for t, c in self.key_usage[key]
            if current_time - t < self.rate_limit_window
        ]


class NoAvailableKeysError(Exception):
    """Custom exception raised when no keys are available from any provider."""

    pass


class KeyPool:
    """Manages a pool of keys from multiple providers, handling rotation and quotas."""

    def __init__(self, providers: list[KeyProvider]):
        if not providers:
            raise ValueError(
                "KeyPool must be initialized with at least one KeyProvider."
            )
        self.providers = deque(providers)
        self._lock = threading.Lock()

    def get_key(self) -> tuple[str, KeyProvider]:
        """
        Retrieves an available API key and its corresponding provider.
        Rotates through providers to distribute load.
        """
        with self._lock:
            for _ in range(len(self.providers)):
                current_provider = self.providers[0]
                try:
                    key = current_provider.get_key()
                    # If a key is successfully retrieved, rotate the providers for next call
                    self.providers.rotate(-1)
                    return key, current_provider
                except NoAvailableKeysError:
                    # This provider has no available keys, rotate and try next
                    print(
                        f"KeyPool: Provider {current_provider.name} has no available keys, trying next."
                    )
                    self.providers.rotate(-1)
            raise NoAvailableKeysError(
                "No available keys from any provider in the pool."
            )

    def record_usage(self, key: str, provider: KeyProvider, cost: float = 1.0):
        """Records usage for a given key with its provider."""
        provider.record_usage(key, cost)

    def penalize_key(self, key: str, provider: KeyProvider, duration: int = 60):
        """Penalizes a specific key from a specific provider."""
        provider.penalize_key(key, duration)


class WaveGateController:
    """
    Validates gate criteria before advancing waves, utilizing a KeyPool to manage
    access based on key availability and rate limits.
    """

    def __init__(self, key_pool: KeyPool):
        self.key_pool = key_pool

    def can_advance_wave(self) -> tuple[bool, str | None, KeyProvider | None]:
        """
        Checks if a wave can advance by attempting to acquire an available key.
        Returns (True, key, provider) if a key is available, otherwise (False, None, None).
        """
        try:
            key, provider = self.key_pool.get_key()
            return True, key, provider
        except NoAvailableKeysError:
            return False, None, None

    def record_wave_completion(
        self, key: str, provider: KeyProvider, cost: float = 1.0
    ):
        """
        Records the completion of a wave, marking the key as used.
        """
        self.key_pool.record_usage(key, provider, cost)

    def penalize_wave(self, key: str, provider: KeyProvider, duration: int = 60):
        """
        Penalizes the key associated with a wave, typically due to an error or failure.
        """
        self.key_pool.penalize_key(key, provider, duration)
