from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, HTTPException, Query

from app.config import settings
from app.models import PartsResponse, PartsStatusResponse
from app.services.cache import build_query_key, create_cache
from app.services.scraper_factory import create_scraper_backend


cache = create_cache()
scraper = create_scraper_backend()


@asynccontextmanager
async def lifespan(_: FastAPI):
    await scraper.startup()
    try:
        yield
    finally:
        await scraper.shutdown()


app = FastAPI(title=settings.app_name, lifespan=lifespan)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "service": settings.app_name}


@app.get("/parts", response_model=PartsResponse)
async def get_parts(
    year: int = Query(..., ge=1930, le=2100),
    make: str = Query(..., min_length=1, max_length=50),
    model: str = Query(..., min_length=1, max_length=80),
    trim: str = Query(..., min_length=1, max_length=80),
    category: str = Query(..., min_length=1, max_length=80),
    part_type: str | None = Query(None, min_length=1, max_length=80),
):
    query_key = build_query_key(year, make, model, trim, category, part_type)
    stale_key = f"{query_key}:stale"
    cooldown_key = f"{query_key}:challenge_cooldown"

    cached = await cache.get(query_key)
    cached_parts, cached_fetched_at = _extract_cached_payload(cached)
    if cached_parts is not None:
        return PartsResponse(
            cache_hit=True,
            query_key=query_key,
            source="cache",
            status="cache_hit_fresh",
            fetched_at=cached_fetched_at,
            stale_age_seconds=_stale_age_seconds(cached_fetched_at),
            parts=cached_parts,
        )

    cooldown_active = await cache.get(cooldown_key)
    if cooldown_active is not None:
        stale_cached = await cache.get(stale_key)
        stale_parts, stale_fetched_at = _extract_cached_payload(stale_cached)
        if stale_parts is not None:
            return PartsResponse(
                cache_hit=True,
                query_key=query_key,
                source="stale-cache",
                status="challenge_cooldown_stale",
                message="Returning stale cache while cooldown is active after a challenge.",
                fetched_at=stale_fetched_at,
                stale_age_seconds=_stale_age_seconds(stale_fetched_at),
                parts=stale_parts,
            )
        raise HTTPException(
            status_code=503,
            detail="temporarily_unavailable: challenge cooldown active and no stale cache",
        )

    try:
        parts = await scraper.fetch_parts(year, make, model, trim, category, part_type)
    except Exception as exc:
        stale_cached = await cache.get(stale_key)
        stale_parts, stale_fetched_at = _extract_cached_payload(stale_cached)

        if "challenge" in str(exc).lower():
            await cache.set(
                cooldown_key,
                {"active": True},
                ttl_seconds=settings.challenge_cooldown_seconds,
            )

        if stale_parts is not None:
            return PartsResponse(
                cache_hit=True,
                query_key=query_key,
                source="stale-cache",
                status="stale_cache_used",
                message=f"Live scrape failed, returning stale cache: {exc}",
                fetched_at=stale_fetched_at,
                stale_age_seconds=_stale_age_seconds(stale_fetched_at),
                parts=stale_parts,
            )

        raise HTTPException(status_code=502, detail=f"scrape_failed: {exc}") from exc

    payload = {
        "parts": parts,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }
    await cache.set(query_key, payload)
    await cache.set(stale_key, payload, ttl_seconds=settings.stale_cache_ttl_seconds)
    return PartsResponse(
        cache_hit=False,
        query_key=query_key,
        source="rockauto",
        status="live_success",
        fetched_at=payload["fetched_at"],
        stale_age_seconds=0,
        parts=parts,
    )


@app.get("/parts/status", response_model=PartsStatusResponse)
async def get_parts_status(
    year: int = Query(..., ge=1930, le=2100),
    make: str = Query(..., min_length=1, max_length=50),
    model: str = Query(..., min_length=1, max_length=80),
    trim: str = Query(..., min_length=1, max_length=80),
    category: str = Query(..., min_length=1, max_length=80),
    part_type: str | None = Query(None, min_length=1, max_length=80),
):
    query_key = build_query_key(year, make, model, trim, category, part_type)
    stale_key = f"{query_key}:stale"
    cooldown_key = f"{query_key}:challenge_cooldown"

    fresh_cached = await cache.get(query_key)
    fresh_parts, fresh_fetched_at = _extract_cached_payload(fresh_cached)

    stale_cached = await cache.get(stale_key)
    stale_parts, stale_fetched_at = _extract_cached_payload(stale_cached)

    challenge_cooldown_active = await cache.get(cooldown_key) is not None

    if fresh_parts is not None:
        recommended_status = "cache_hit_fresh"
    elif stale_parts is not None and challenge_cooldown_active:
        recommended_status = "challenge_cooldown_stale"
    elif stale_parts is not None:
        recommended_status = "stale_cache_available"
    elif challenge_cooldown_active:
        recommended_status = "temporarily_unavailable"
    else:
        recommended_status = "live_scrape_needed"

    return PartsStatusResponse(
        query_key=query_key,
        has_fresh_cache=fresh_parts is not None,
        fresh_fetched_at=fresh_fetched_at,
        fresh_age_seconds=_stale_age_seconds(fresh_fetched_at),
        has_stale_cache=stale_parts is not None,
        stale_fetched_at=stale_fetched_at,
        stale_age_seconds=_stale_age_seconds(stale_fetched_at),
        challenge_cooldown_active=challenge_cooldown_active,
        recommended_status=recommended_status,
    )


def _extract_cached_payload(payload: Any) -> tuple[list[dict] | None, str | None]:
    if payload is None:
        return None, None
    if isinstance(payload, list):
        # Backward compatibility with earlier cache format.
        return payload, None
    if isinstance(payload, dict) and isinstance(payload.get("parts"), list):
        return payload["parts"], payload.get("fetched_at")
    return None, None


def _stale_age_seconds(fetched_at: str | None) -> int | None:
    if not fetched_at:
        return None
    try:
        parsed = datetime.fromisoformat(fetched_at.replace("Z", "+00:00"))
        return max(0, int((datetime.now(timezone.utc) - parsed).total_seconds()))
    except ValueError:
        return None
