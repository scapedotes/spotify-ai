"""In-memory TTL analytical query caching engine.

Provides thread-safe caching with configurable TTL and manual/automatic invalidation.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import threading
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


@dataclass
class CacheEntry:
    """Single cached query entry with expiration timestamp."""

    value: Any
    expires_at: datetime


class QueryCache:
    """In-memory TTL query cache for heavy analytics queries."""

    def __init__(self, default_ttl_seconds: int = 300) -> None:
        self.default_ttl = default_ttl_seconds
        self._store: Dict[str, CacheEntry] = {}
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> Optional[Any]:
        """Retrieve a cached query result if not expired."""
        with self._lock:
            entry = self._store.get(key)
            if not entry:
                self.misses += 1
                return None

            now = datetime.now(timezone.utc)
            if now >= entry.expires_at:
                del self._store[key]
                self.misses += 1
                return None

            self.hits += 1
            return entry.value

    def set(self, key: str, value: Any, ttl_seconds: Optional[int] = None) -> None:
        """Store a query result in cache with TTL."""
        ttl = ttl_seconds if ttl_seconds is not None else self.default_ttl
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl)
        with self._lock:
            self._store[key] = CacheEntry(value=value, expires_at=expires_at)

    def clear(self) -> int:
        """Clear all entries from the query cache. Returns count cleared."""
        with self._lock:
            count = len(self._store)
            self._store.clear()
            return count

    def get_stats(self) -> Dict[str, Any]:
        """Return cache health metrics."""
        with self._lock:
            total_requests = self.hits + self.misses
            hit_ratio = (
                (self.hits / total_requests * 100.0) if total_requests > 0 else 0.0
            )
            active_entries = len(self._store)
            return {
                "active_entries": active_entries,
                "hits": self.hits,
                "misses": self.misses,
                "total_requests": total_requests,
                "hit_ratio_percent": round(hit_ratio, 1),
            }


# Global singleton cache instance
global_query_cache = QueryCache(default_ttl_seconds=300)
