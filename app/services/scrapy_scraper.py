from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from scrapy import signals
from scrapy.crawler import CrawlerProcess
from scrapy.utils.project import get_project_settings

from app.config import settings
from app.services.scrapy_spider import RockAutoPartsSpider


@dataclass
class ScrapyRunResult:
    parts: list[dict]
    error: str | None = None


class ScrapyRockAutoScraper:
    def __init__(self) -> None:
        self._process: CrawlerProcess | None = None
        self._running = False

    async def startup(self) -> None:
        # Scrapy does not need async startup, but we keep parity with other backends.
        return None

    async def shutdown(self) -> None:
        if self._process and self._running:
            self._process.stop()
        self._process = None
        self._running = False

    async def fetch_parts(
        self,
        year: int,
        make: str,
        model: str,
        trim: str,
        category: str,
        part_type: str | None = None,
    ) -> list[dict]:
        result = self._run_crawl(year, make, model, trim, category, part_type)
        if result.error:
            raise RuntimeError(result.error)
        return result.parts[: settings.max_results_per_query]

    def _run_crawl(
        self,
        year: int,
        make: str,
        model: str,
        trim: str,
        category: str,
        part_type: str | None,
    ) -> ScrapyRunResult:
        collected: list[dict] = []
        error_box: dict[str, Any] = {"error": None}

        settings_obj = get_project_settings()
        self._process = CrawlerProcess(settings_obj)
        self._running = True

        def _item_collected(item: dict) -> None:
            collected.append(item)

        def _handle_spider_error(failure) -> None:
            error_box["error"] = str(failure.value)

        crawler = self._process.create_crawler(RockAutoPartsSpider)
        crawler.signals.connect(_item_collected, signal=signals.item_scraped)
        crawler.signals.connect(_handle_spider_error, signal=signals.spider_error)

        self._process.crawl(
            crawler,
            year=str(year),
            make=make,
            model=model,
            trim=trim,
            category=category,
            part_type=part_type,
        )
        self._process.start(stop_after_crawl=True)
        self._running = False

        error = error_box.get("error")
        return ScrapyRunResult(parts=collected, error=error)
