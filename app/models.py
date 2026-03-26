from pydantic import BaseModel, HttpUrl


class PartItem(BaseModel):
    name: str
    brand: str | None = None
    price: str | None = None
    link: HttpUrl | None = None
    notes: str | None = None
    stock: str | None = None


class PartsResponse(BaseModel):
    cache_hit: bool
    query_key: str
    source: str
    status: str
    message: str | None = None
    fetched_at: str | None = None
    stale_age_seconds: int | None = None
    parts: list[PartItem]


class PartsStatusResponse(BaseModel):
    query_key: str
    has_fresh_cache: bool
    fresh_fetched_at: str | None = None
    fresh_age_seconds: int | None = None
    has_stale_cache: bool
    stale_fetched_at: str | None = None
    stale_age_seconds: int | None = None
    challenge_cooldown_active: bool
    recommended_status: str
