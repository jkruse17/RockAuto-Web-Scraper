from __future__ import annotations

import asyncio
from datetime import datetime
import html as html_lib
import json
from pathlib import Path
import random
import re
import time
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutError,
    async_playwright,
)

from app.config import settings


class RockAutoScraper:
    def __init__(self):
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None

        self._scrape_lock = asyncio.Semaphore(settings.max_concurrent_scrapes)
        self._throttle_lock = asyncio.Lock()
        self._last_scrape_started_at = 0.0

    async def startup(self) -> None:
        self._playwright = await async_playwright().start()

        self._browser = await self._playwright.chromium.launch(
            headless=settings.playwright_headless,
            args=[
                "--disable-blink-features=AutomationControlled",
            ],
        )

        user_agent = (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/125.0.0.0 Safari/537.36"
        )

        self._context = await self._browser.new_context(
            user_agent=user_agent,
            locale=settings.playwright_locale,
            timezone_id=settings.playwright_timezone,
            viewport={"width": 1366, "height": 900},
            extra_http_headers={
                "Accept-Language": "en-US,en;q=0.9",
                "Upgrade-Insecure-Requests": "1",
                "DNT": "1",
            },
        )

    async def shutdown(self) -> None:
        if self._context:
            await self._context.close()
            self._context = None
        if self._browser:
            await self._browser.close()
            self._browser = None
        if self._playwright:
            await self._playwright.stop()
            self._playwright = None

    async def fetch_parts(
        self,
        year: int,
        make: str,
        model: str,
        trim: str,
        category: str,
        part_type: str | None = None,
    ) -> list[dict]:
        if not self._context:
            raise RuntimeError("Scraper is not initialized. Did startup run?")

        async with self._scrape_lock:
            await self._enforce_minimum_gap()
            page = await self._context.new_page()
            debug_run_dir = self._prepare_debug_run_dir(year, make, model, trim, category)
            try:
                await self._navigate_catalog(
                    page,
                    year,
                    make,
                    model,
                    trim,
                    category,
                    part_type,
                    debug_run_dir,
                )
                await self._human_pause(1.0, 2.2)

                await page.wait_for_load_state("networkidle")
                await self._capture_debug_html(page, debug_run_dir, "90_final_page")
                await self._raise_if_challenge(page, debug_run_dir, "91_final_challenge")

                html = await page.content()
                parts = self._parse_parts_from_html(html)
                return parts[: settings.max_results_per_query]
            except PlaywrightTimeoutError as exc:
                raise RuntimeError(
                    "Timed out while waiting for RockAuto page interactions"
                ) from exc
            finally:
                await page.close()

    async def _enforce_minimum_gap(self) -> None:
        async with self._throttle_lock:
            now = time.monotonic()
            elapsed = now - self._last_scrape_started_at
            wait_for = settings.min_seconds_between_scrapes - elapsed
            if wait_for > 0:
                await asyncio.sleep(wait_for + random.uniform(0.15, 0.9))
            self._last_scrape_started_at = time.monotonic()

    async def _human_pause(self, low: float, high: float) -> None:
        await asyncio.sleep(random.uniform(low, high))

    async def _navigate_catalog(
        self,
        page: Page,
        year: int,
        make: str,
        model: str,
        trim: str,
        category: str,
        part_type: str | None,
        debug_run_dir: Path | None,
    ) -> None:
        make_slug = self._slugify_catalog_value(make)
        make_url = urljoin(settings.rockauto_base_url, f"/en/catalog/{make_slug}")

        await page.goto(
            make_url,
            wait_until="domcontentloaded",
            timeout=settings.request_timeout_seconds * 1000,
        )
        await self._human_pause(0.8, 1.4)
        await self._capture_debug_html(page, debug_run_dir, "10_make")
        await self._raise_if_challenge(page, debug_run_dir, "11_make_challenge")

        await self._open_catalog_link(page, [str(year)], f"year={year}")
        await self._human_pause(0.4, 1.1)
        await self._capture_debug_html(page, debug_run_dir, "20_year")
        await self._raise_if_challenge(page, debug_run_dir, "21_year_challenge")

        await self._open_catalog_link(page, [model], f"model={model}")
        await self._human_pause(0.4, 1.1)
        await self._capture_debug_html(page, debug_run_dir, "30_model")
        await self._raise_if_challenge(page, debug_run_dir, "31_model_challenge")

        await self._open_trim_if_present(page, make_slug, year, model, trim)
        await self._human_pause(0.4, 1.1)
        await self._capture_debug_html(page, debug_run_dir, "40_trim")
        await self._raise_if_challenge(page, debug_run_dir, "41_trim_challenge")

        await self._open_catalog_link(page, [category], f"category={category}")
        await self._capture_debug_html(page, debug_run_dir, "50_category")

        if part_type:
            await self._open_catalog_link(page, [part_type], f"part_type={part_type}")
            await self._capture_debug_html(page, debug_run_dir, "60_part_type")

    async def _open_catalog_link(
        self, page: Page, target_texts: list[str], friendly_label: str
    ) -> None:
        links = await page.eval_on_selector_all(
            "a[href]",
            """
            (els) => els
              .map(e => ({
                text: (e.textContent || '').trim(),
                href: e.getAttribute('href') || ''
              }))
              .filter(e => e.text.length > 0)
            """,
        )

        normalized_targets = [self._normalize_text(value) for value in target_texts]
        candidates: list[dict] = []
        for link in links:
            link_text_normalized = self._normalize_text(link["text"])
            for target in normalized_targets:
                if target and target in link_text_normalized:
                    candidates.append(link)
                    break

        if not candidates:
            raise RuntimeError(f"Unable to find link for {friendly_label}")

        candidates.sort(
            key=lambda item: abs(
                len(self._normalize_text(item["text"]))
                - min(len(x) for x in normalized_targets if x)
            )
        )
        selected = candidates[0]
        href = selected.get("href", "")
        if not href:
            raise RuntimeError(f"Matched empty href for {friendly_label}")

        next_url = href if href.startswith("http") else urljoin(settings.rockauto_base_url, href)
        await page.goto(
            next_url,
            wait_until="domcontentloaded",
            timeout=settings.request_timeout_seconds * 1000,
        )

    async def _open_trim_if_present(
        self, page: Page, make_slug: str, year: int, model: str, trim: str
    ) -> None:
        model_slug = self._slugify_catalog_value(model)
        prefix = f"/en/catalog/{make_slug},{year},{model_slug},"

        links = await page.eval_on_selector_all(
            "a[href]",
            """
            (els) => els
              .map(e => ({
                text: (e.textContent || '').trim(),
                href: e.getAttribute('href') || ''
              }))
              .filter(e => e.text.length > 0)
            """,
        )
        engine_links = [
            link
            for link in links
            if link["href"].startswith(prefix)
            and any(token in link["text"].upper() for token in ["L", "V", "ELECTRIC", "GAS"])
        ]

        if not engine_links:
            return

        normalized_trim = self._normalize_text(trim)
        matching_links = [
            link
            for link in engine_links
            if normalized_trim in self._normalize_text(link["text"])
        ]

        if not matching_links:
            available = ", ".join(link["text"] for link in engine_links[:8])
            raise RuntimeError(
                f"Unable to find trim='{trim}'. Available trims include: {available}"
            )

        href = matching_links[0]["href"]
        next_url = href if href.startswith("http") else urljoin(settings.rockauto_base_url, href)
        await page.goto(
            next_url,
            wait_until="domcontentloaded",
            timeout=settings.request_timeout_seconds * 1000,
        )

    async def _raise_if_challenge(
        self, page: Page, debug_run_dir: Path | None, step_name: str
    ) -> None:
        content = (await page.content()).lower()
        challenge_markers = [
            "captchawrapper",
            "security code",
            "please enter your email address and the security code",
        ]
        if any(marker in content for marker in challenge_markers):
            await self._capture_debug_html(page, debug_run_dir, step_name)
            raise RuntimeError(
                "RockAuto challenge page detected; reduce request rate and retry later from a trusted residential network"
            )

    def _prepare_debug_run_dir(
        self, year: int, make: str, model: str, trim: str, category: str
    ) -> Path | None:
        if not settings.debug_capture_html:
            return None

        root = Path(settings.debug_capture_dir)
        root.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
        base_name = "_".join(
            [
                str(year),
                self._safe_file_component(make),
                self._safe_file_component(model),
                self._safe_file_component(trim),
                self._safe_file_component(category),
            ]
        )
        run_dir = root / f"{timestamp}_{base_name}"
        run_dir.mkdir(parents=True, exist_ok=True)
        return run_dir

    async def _capture_debug_html(
        self, page: Page, debug_run_dir: Path | None, step_name: str
    ) -> None:
        if debug_run_dir is None:
            return

        html = await page.content()
        safe_step = self._safe_file_component(step_name)
        out_path = debug_run_dir / f"{safe_step}.html"
        out_path.write_text(html, encoding="utf-8")

        meta_path = debug_run_dir / "_meta.txt"
        with meta_path.open("a", encoding="utf-8") as file:
            file.write(f"{safe_step}\t{page.url}\n")

    def _normalize_text(self, value: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()

    def _slugify_catalog_value(self, value: str) -> str:
        # RockAuto catalog URLs commonly use '+' between words.
        return re.sub(r"\s+", "+", value.strip().lower())

    def _safe_file_component(self, value: str) -> str:
        cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", value.strip())
        cleaned = cleaned.strip("_")
        return cleaned[:80] or "value"

    def _parse_parts_from_html(self, html: str) -> list[dict]:
        soup = BeautifulSoup(html, "html.parser")
        listing_results = self._parse_listing_containers(soup)
        if listing_results:
            return listing_results

        part_rows = self._candidate_part_rows(soup)

        results: list[dict] = []
        seen: set[tuple[str, str | None, str | None]] = set()
        for row in part_rows:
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
            price_el = row.select_one("span[class*='price'], td[class*='price']")
            brand_el = row.select_one("span[class*='manufacturer'], td[class*='manufacturer'], td[class*='brand']")
            link_el = row.select_one("a[href*='moreinfo'], a[href*='partnum'], a[href*='catalog']")
            notes_el = row.select_one("span[class*='note'], td[class*='note']")
            stock_el = row.select_one("span[class*='stock'], td[class*='stock']")

            name = name_el.get_text(strip=True) if name_el else ""
            if not name:
                continue

            if name.lower() in {"part number search", "help", "cart"}:
                continue

            link = None
            if link_el and link_el.get("href"):
                link = urljoin(settings.rockauto_base_url, link_el.get("href"))

            price_value = price_el.get_text(strip=True) if price_el else self._first_price_from_row(row)
            brand_value = brand_el.get_text(strip=True) if brand_el else None
            notes_value = notes_el.get_text(strip=True) if notes_el else None
            stock_value = stock_el.get_text(strip=True) if stock_el else self._first_stock_from_row(row)

            # Reduce false positives from navigation-heavy tables by requiring at least one supporting signal.
            if not any([price_value, brand_value, notes_value, stock_value]):
                continue

            dedupe_key = (name.lower(), brand_value.lower() if brand_value else None, price_value)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)

            results.append(
                {
                    "name": name,
                    "brand": brand_value,
                    "price": price_value,
                    "link": link,
                    "notes": notes_value,
                    "stock": stock_value,
                }
            )

        return results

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
                urljoin(settings.rockauto_base_url, link_el.get("href"))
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

    def _candidate_part_rows(self, soup: BeautifulSoup) -> list:
        selectors = [
            "tr[id*='listing']",
            "tr[class*='listing']",
            "table.tbl tr",
            "tr",
        ]
        seen_ids: set[int] = set()
        ordered_rows: list = []
        for selector in selectors:
            for row in soup.select(selector):
                row_id = id(row)
                if row_id in seen_ids:
                    continue
                seen_ids.add(row_id)
                ordered_rows.append(row)
        return ordered_rows

    def _first_price_from_row(self, row) -> str | None:
        text = row.get_text(" ", strip=True)
        match = re.search(r"\$\s?\d+(?:[\.,]\d{2})?", text)
        return match.group(0) if match else None

    def _first_stock_from_row(self, row) -> str | None:
        text = row.get_text(" ", strip=True).lower()
        if "in stock" in text:
            return "In Stock"
        if "out of stock" in text:
            return "Out of Stock"
        return None
