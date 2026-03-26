from __future__ import annotations

import asyncio
import hashlib
import json
import time
from typing import Any

from app.config import settings

try:
    from redis.asyncio import Redis
except Exception:  # pragma: no cover
    Redis = None  # type: ignore[assignment]


def build_query_key(
    year: int,
    make: str,
    model: str,
    trim: str,
    category: str,
    part_type: str | None = None,
) -> str:
    normalized = {
        "year": int(year),
        "make": make.strip().lower(),
        "model": model.strip().lower(),
        "trim": trim.strip().lower(),
        "category": category.strip().lower(),
        "part_type": (part_type or "").strip().lower(),
    }
    raw = json.dumps(normalized, separators=(",", ":"), sort_keys=True)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"rockauto:parts:{digest}"


class InMemoryTTLCache:
    def __init__(self, ttl_seconds: int):
        self.ttl_seconds = ttl_seconds
        self._data: dict[str, tuple[float, Any]] = {}
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> Any | None:
        async with self._lock:
            item = self._data.get(key)
            if not item:
                return None

            expires_at, value = item
            if expires_at < time.time():
                self._data.pop(key, None)
                return None
            return value

    async def set(self, key: str, value: Any, ttl_seconds: int | None = None) -> None:
        ttl = ttl_seconds if ttl_seconds is not None else self.ttl_seconds
        async with self._lock:
            self._data[key] = (time.time() + ttl, value)


class RedisCache:
    def __init__(self, redis_url: str, ttl_seconds: int):
        if Redis is None:
            raise RuntimeError("redis package is not installed")
        self.ttl_seconds = ttl_seconds
        self.client = Redis.from_url(redis_url, decode_responses=True)

    async def get(self, key: str) -> Any | None:
        raw = await self.client.get(key)
        if raw is None:
            return None
        return json.loads(raw)

    async def set(self, key: str, value: Any, ttl_seconds: int | None = None) -> None:
        ttl = ttl_seconds if ttl_seconds is not None else self.ttl_seconds
        raw = json.dumps(value)
        await self.client.set(key, raw, ex=ttl)


def create_cache() -> InMemoryTTLCache | RedisCache:
    backend = settings.cache_backend.strip().lower()
    if backend == "redis":
        return RedisCache(settings.redis_url, settings.cache_ttl_seconds)
    return InMemoryTTLCache(settings.cache_ttl_seconds)
