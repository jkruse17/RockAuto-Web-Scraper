from app.config import settings
from app.services.scraper import RockAutoScraper
from app.services.scrapy_scraper import ScrapyRockAutoScraper


def create_scraper_backend() -> RockAutoScraper | ScrapyRockAutoScraper:
    backend = settings.scraper_backend.strip().lower()
    if backend == "scrapy":
        return ScrapyRockAutoScraper()
    return RockAutoScraper()
