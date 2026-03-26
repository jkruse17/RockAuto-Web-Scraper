from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "RockAuto Lookup API"
    rockauto_base_url: str = "https://www.rockauto.com/"
    request_timeout_seconds: int = 45

    min_seconds_between_scrapes: float = 3.0
    max_results_per_query: int = 50

    cache_backend: str = "memory"  # memory | redis
    cache_ttl_seconds: int = 21600
    stale_cache_ttl_seconds: int = 604800
    challenge_cooldown_seconds: int = 300
    redis_url: str = "redis://localhost:6379/0"

    scraper_backend: str = "playwright"  # playwright | scrapy
    scrapy_use_playwright: bool = True

    playwright_headless: bool = True
    playwright_locale: str = "en-US"
    playwright_timezone: str = "America/Chicago"

    debug_capture_html: bool = False
    debug_capture_dir: str = "debug_html"

    # Keep traffic low and predictable from one residential IP.
    max_concurrent_scrapes: int = 1

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )


settings = Settings()
