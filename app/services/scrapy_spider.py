from __future__ import annotations

from datetime import datetime
import html as html_lib
import json
from pathlib import Path
import re
from urllib.parse import urljoin

import scrapy
from scrapy_playwright.page import PageMethod

from app.config import settings
from bs4 import BeautifulSoup
from scrapy.exceptions import CloseSpider


class RockAutoPartsSpider(scrapy.Spider):
    name = "rockauto_parts"

    custom_settings = {
        "ROBOTSTXT_OBEY": False,
        "CONCURRENT_REQUESTS": 1,
        "DOWNLOAD_DELAY": 1.2,
        "RANDOMIZE_DOWNLOAD_DELAY": True,
        "AUTOTHROTTLE_ENABLED": True,
        "AUTOTHROTTLE_START_DELAY": 1.0,
        "AUTOTHROTTLE_MAX_DELAY": 8.0,
        "AUTOTHROTTLE_TARGET_CONCURRENCY": 1.0,
        "USER_AGENT": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/125.0.0.0 Safari/537.36"
        ),
        "TWISTED_REACTOR": "twisted.internet.asyncioreactor.AsyncioSelectorReactor",
        "DOWNLOAD_HANDLERS": {
            "http": "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler",
            "https": "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler",
        },
        "PLAYWRIGHT_BROWSER_TYPE": "chromium",
        "PLAYWRIGHT_LAUNCH_OPTIONS": {"headless": True},
        "PLAYWRIGHT_DEFAULT_NAVIGATION_TIMEOUT": 45000,
        "LOG_LEVEL": "ERROR",
    }

    def __init__(
        self,
        year: str,
        make: str,
        model: str,
        trim: str,
        category: str,
        part_type: str | None = None,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.year = str(year)
        self.make = make
        self.model = model
        self.trim = trim
        self.category = category
        self.part_type = part_type
        self.base_url = "https://www.rockauto.com/"

    def start_requests(self):
        make_slug = self._slugify(self.make)
        url = urljoin(self.base_url, f"/en/catalog/{make_slug}")
        yield scrapy.Request(url, callback=self.parse_year, meta=self._playwright_meta())

    def parse_year(self, response: scrapy.http.Response):
        self._capture_debug_html(response, "20_year")
        self._raise_if_challenge(response)
        next_url = self._find_next_url(response, [self.year], f"year={self.year}")
        yield scrapy.Request(next_url, callback=self.parse_model, meta=self._playwright_meta())

    def parse_model(self, response: scrapy.http.Response):
        self._capture_debug_html(response, "30_model")
        self._raise_if_challenge(response)
        next_url = self._find_next_url(response, [self.model], f"model={self.model}")
        yield scrapy.Request(next_url, callback=self.parse_trim, meta=self._playwright_meta())

    def parse_trim(self, response: scrapy.http.Response):
        self._capture_debug_html(response, "40_trim")
        self._raise_if_challenge(response)

        trim_url = self._find_trim_url(response, self.trim)
        if trim_url is None:
            raise CloseSpider(reason=f"trim_not_found:{self.trim}")

        yield scrapy.Request(trim_url, callback=self.parse_category, meta=self._playwright_meta())

    def parse_category(self, response: scrapy.http.Response):
        self._raise_if_challenge(response)
        self._capture_debug_html(response, "50_category")
        next_url = self._find_next_url(response, [self.category], f"category={self.category}")
        if self.part_type:
            yield scrapy.Request(next_url, callback=self.parse_part_type, meta=self._playwright_meta())
        else:
            yield scrapy.Request(next_url, callback=self.parse_parts, meta=self._playwright_meta())

    def parse_part_type(self, response: scrapy.http.Response):
        self._raise_if_challenge(response)
        self._capture_debug_html(response, "60_part_type")
        next_url = self._find_next_url(response, [self.part_type], f"part_type={self.part_type}")
        yield scrapy.Request(next_url, callback=self.parse_parts, meta=self._playwright_meta())

    def parse_parts(self, response: scrapy.http.Response):
        self._raise_if_challenge(response)

        self._capture_debug_html(response, "90_final_page")

        soup = BeautifulSoup(response.text, "html.parser")
        listing_results = self._parse_listing_containers(soup)
        if listing_results:
            for item in listing_results:
                yield item
            return

        rows = soup.select("tr")
        seen: set[tuple[str, str | None, str | None]] = set()

        for row in rows:
            name_el = row.select_one(
                ", ".join(
                    [
                        "span.parttype",
                        "span.nospan",
                        "span[class*='partnumber']",
                        "td[class*='partnumber']",
                        "td[class*='description']",
                        "a[href*='catalog']",
                    ]
                )
            )
            if not name_el:
                continue

            name = name_el.get_text(strip=True)
            if not name or name.lower() in {"part number search", "help", "cart"}:
                continue

            brand_el = row.select_one("span[class*='manufacturer'], td[class*='manufacturer'], td[class*='brand']")
            price_el = row.select_one("span[class*='price'], td[class*='price']")
            notes_el = row.select_one("span[class*='note'], td[class*='note']")
            stock_el = row.select_one("span[class*='stock'], td[class*='stock']")
            link_el = row.select_one("a[href*='moreinfo'], a[href*='partnum'], a[href*='catalog']")

            brand = brand_el.get_text(strip=True) if brand_el else None
            price = price_el.get_text(strip=True) if price_el else self._first_price(row.get_text(" ", strip=True))
            notes = notes_el.get_text(strip=True) if notes_el else None
            stock = stock_el.get_text(strip=True) if stock_el else self._stock_from_text(row.get_text(" ", strip=True))

            if not any([price, brand, notes, stock]):
                continue

            dedupe_key = (name.lower(), brand.lower() if brand else None, price)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)

            link = None
            if link_el and link_el.get("href"):
                link = urljoin(self.base_url, link_el.get("href"))

            yield {
                "name": name,
                "brand": brand,
                "price": price,
                "link": link,
                "notes": notes,
                "stock": stock,
            }

    def _parse_listing_containers(self, soup: BeautifulSoup) -> list[dict]:
        price_by_id: dict[str, str] = {}
        for price_el in soup.select("span[id^='dprice'][id$='[v]']"):
            price_id = price_el.get("id", "")
            match = re.match(r"dprice\[(\d+)\]\[v\]", price_id)
            if not match:
                continue
            price_by_id[match.group(1)] = price_el.get_text(strip=True)

        results: list[dict] = []
        seen: set[tuple[str, str | None, str | None]] = set()

        for container in soup.select("tbody[id^='listingcontainer']"):
            container_id = container.get("id", "")
            match = re.match(r"listingcontainer\[(\d+)\]", container_id)
            if not match:
                continue
            listing_id = match.group(1)

            brand_el = container.select_one(".listing-final-manufacturer")
            part_el = container.select_one(".listing-final-partnumber")
            notes_el = container.select_one(".listing-footnote-text")
            link_el = container.select_one("a[href*='moreinfo']")

            brand = brand_el.get_text(strip=True) if brand_el else None
            part = part_el.get_text(strip=True) if part_el else None
            notes = notes_el.get_text(" ", strip=True) if notes_el else None
            price = price_by_id.get(listing_id)
            link = (
                urljoin(self.base_url, link_el.get("href"))
                if link_el and link_el.get("href")
                else None
            )

            if not part or not brand or not notes:
                supplemental = soup.find(
                    "input",
                    id=f"listing_data_supplemental[{listing_id}]",
                )
                if supplemental and supplemental.get("value"):
                    try:
                        supplemental_json = json.loads(
                            html_lib.unescape(supplemental.get("value", ""))
                        )
                    except json.JSONDecodeError:
                        supplemental_json = {}

                    if not part:
                        part = supplemental_json.get("partnumber") or part
                    if not brand:
                        brand = supplemental_json.get("catalogname") or brand
                    if not notes:
                        notes_candidates = [
                            supplemental_json.get("sortgrouptext"),
                            supplemental_json.get("paramdesc"),
                        ]
                        notes = " - ".join([n for n in notes_candidates if n]) or None

            if not part:
                continue

            if not any([price, brand, notes]):
                continue

            dedupe_key = (part.lower(), brand.lower() if brand else None, price)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)

            results.append(
                {
                    "name": part,
                    "brand": brand,
                    "price": price,
                    "link": link,
                    "notes": notes,
                    "stock": None,
                }
            )

        return results

    def _playwright_meta(self) -> dict:
        if not settings.scrapy_use_playwright:
            return {}
        return {
            "playwright": True,
            "playwright_page_methods": [
                PageMethod("wait_for_load_state", "domcontentloaded"),
                PageMethod("wait_for_load_state", "networkidle"),
            ],
        }

    def _find_next_url(self, response: scrapy.http.Response, target_texts: list[str], label: str) -> str:
        links = self._extract_links(response)
        normalized_targets = [self._normalize_text(x) for x in target_texts]

        candidates = []
        for link in links:
            text_n = self._normalize_text(link["text"])
            for target in normalized_targets:
                if target and target in text_n:
                    candidates.append(link)
                    break

        if not candidates:
            raise CloseSpider(reason=f"link_not_found:{label}")

        candidates.sort(
            key=lambda item: abs(
                len(self._normalize_text(item["text"]))
                - min(len(x) for x in normalized_targets if x)
            )
        )
        href = candidates[0]["href"]
        return href if href.startswith("http") else urljoin(self.base_url, href)

    def _find_trim_url(self, response: scrapy.http.Response, trim: str) -> str | None:
        links = self._extract_links(response)
        normalized_trim = self._normalize_text(trim)

        for link in links:
            text = link["text"]
            if not any(token in text.upper() for token in ["L", "V", "ELECTRIC", "GAS"]):
                continue
            if normalized_trim in self._normalize_text(text):
                href = link["href"]
                return href if href.startswith("http") else urljoin(self.base_url, href)
        return None

    def _extract_links(self, response: scrapy.http.Response) -> list[dict[str, str]]:
        links: list[dict[str, str]] = []
        for anchor in response.css("a[href]"):
            text = (anchor.css("::text").get() or "").strip()
            href = (anchor.attrib.get("href") or "").strip()
            if text and href:
                links.append({"text": text, "href": href})
        return links

    def _raise_if_challenge(self, response: scrapy.http.Response) -> None:
        text = response.text.lower()
        markers = [
            "captchawrapper",
            "security code",
            "please enter your email address and the security code",
        ]
        if any(marker in text for marker in markers):
            raise CloseSpider(reason="challenge_detected")

    def _capture_debug_html(self, response: scrapy.http.Response, step_name: str) -> None:
        if not settings.debug_capture_html:
            return

        root = Path(settings.debug_capture_dir)
        root.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
        safe_step = re.sub(r"[^a-zA-Z0-9._-]+", "_", step_name).strip("_")
        out_path = root / f"{timestamp}_scrapy_{safe_step}.html"
        out_path.write_text(response.text, encoding="utf-8")

    def _normalize_text(self, value: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()

    def _slugify(self, value: str) -> str:
        return re.sub(r"\s+", "+", value.strip().lower())

    def _first_price(self, text: str) -> str | None:
        match = re.search(r"\$\s?\d+(?:[\.,]\d{2})?", text)
        return match.group(0) if match else None

    def _stock_from_text(self, text: str) -> str | None:
        lowered = text.lower()
        if "in stock" in lowered:
            return "In Stock"
        if "out of stock" in lowered:
            return "Out of Stock"
        return None
