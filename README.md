# RockAuto Web Scraper (Low Volume, On Demand)

This project is a starter for low-volume, on-demand RockAuto lookups with:

- FastAPI endpoint (`GET /parts`)
- Playwright browser automation for JS-heavy pages
- BeautifulSoup parsing of rendered HTML
- Cache layer (in-memory or Redis)
- Throttling and session reuse to reduce repeated site hits

## Important Notes

- Respect RockAuto terms of use and robots/crawling constraints.
- Keep traffic conservative from a single IP (this scaffold defaults to `max_concurrent_scrapes=1`).
- Do not use this for high-volume mirroring.

## Architecture Flow

1. Client calls `GET /parts?year=...&make=...&model=...&trim=...&category=...&part_type=...`.
2. FastAPI validates query params and builds a normalized cache key.
3. Cache lookup occurs first:
	 - If hit: return cached JSON immediately.
	 - If miss: continue to scraper.
4. Scraper reuses one browser context (shared cookies/session), applies minimum gap throttling + jitter, then:
	 - opens RockAuto
	 - navigates make -> year -> model -> trim/engine -> category
	 - waits for result content
	 - extracts parts from rendered HTML
5. API writes fresh result to cache with TTL.
6. API returns `PartsResponse` JSON.

## Suggested Project Structure

```text
.
|-- app/
|   |-- __init__.py
|   |-- config.py
|   |-- main.py
|   |-- models.py
|   `-- services/
|       |-- __init__.py
|       |-- cache.py
|       `-- scraper.py
|-- .env.example
|-- requirements.txt
`-- README.md
```

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium
copy .env.example .env
uvicorn app.main:app --reload
```

## Scraper Backend Selection

You can switch between Playwright and Scrapy backends:

```env
SCRAPER_BACKEND=playwright
```

Options:

- `playwright` (default, JS-heavy navigation)
- `scrapy` (HTML-first parsing with conservative throttling)

Scrapy can optionally use Playwright rendering for JS-heavy pages:

```env
SCRAPY_USE_PLAYWRIGHT=true
```

## Example API Request

```bash
curl "http://127.0.0.1:8000/parts?year=2017&make=Toyota&model=Camry&trim=2.5L%20L4&category=Brake%20%26%20Wheel%20Hub&part_type=Brake%20Pad"
```

## Example Response Shape

```json
{
	"cache_hit": false,
	"query_key": "rockauto:parts:a1b2c3d4e5f67890",
	"source": "rockauto",
	"parts": [
		{
			"name": "Disc Brake Pad Set",
			"brand": "BOSCH",
			"price": "$42.79",
			"link": "https://www.rockauto.com/en/moreinfo.php?pk=...",
			"notes": "Front",
			"stock": "In Stock"
		}
	]
}
```

## Caching Strategy

- Key is derived from normalized query (`year/make/model/trim/category/part_type`) and hashed:
	- Example pattern: `rockauto:parts:<sha256-prefix>`
- TTL defaults to 6 hours (`CACHE_TTL_SECONDS=21600`)
- Stale fallback cache can be kept longer (`STALE_CACHE_TTL_SECONDS`, default 7 days)
- Challenge cooldown window prevents repeated immediate retries (`CHALLENGE_COOLDOWN_SECONDS`)
- Backends:
	- `memory` (single-process, fastest to start)
	- `redis` (shared cache across API instances)

## Anti-Blocking Tactics Included (No Proxies)

- Browser session reuse (single persistent Playwright context)
- Realistic UA + basic browser-like headers
- Strict throttling between scrapes (`MIN_SECONDS_BETWEEN_SCRAPES`)
- Random jitter delays between interactions
- Single concurrent scrape by default

## Selector Tuning

RockAuto markup can change. The code uses selector fallbacks, but you should verify and tune in `app/services/scraper.py`:

- Catalog navigation in `_navigate_catalog`
- Link matching logic in `_open_catalog_link`
- Extraction selectors in `_parse_parts_from_html`

If RockAuto serves a challenge page, the scraper raises a clear error (`challenge page detected`) instead of failing with ambiguous selector errors.

Use Playwright headed mode while tuning:

```env
PLAYWRIGHT_HEADLESS=false
```

Enable step-by-step HTML snapshots while tuning selectors/challenges:

```env
DEBUG_CAPTURE_HTML=true
DEBUG_CAPTURE_DIR=debug_html
```

When enabled, each scrape writes a timestamped folder under `debug_html/` with:

- `10_make.html`, `20_year.html`, `30_model.html`, `40_trim.html`, `50_category.html`
- challenge snapshots when blocked (for example `31_model_challenge.html`)
- `_meta.txt` mapping each step file to its URL

## FastAPI Endpoint

Main endpoint is in `app/main.py` and wires:

- query validation
- cache read/write
- scraper call
- typed JSON response model

Response `status` values include:

- `live_success`: fresh scrape succeeded
- `cache_hit_fresh`: fresh cache used
- `stale_cache_used`: scrape failed and stale cache was returned
- `challenge_cooldown_stale`: stale cache returned while cooldown is active

Additional endpoint:

- `GET /parts/status` with the same query parameters as `/parts`
- Returns whether fresh cache, stale cache, and challenge cooldown are active
- Includes `recommended_status` to help your frontend decide how to handle the next `/parts` call

## Practical Production Notes

- Add structured logging with request IDs and scrape durations.
- Add retry policy with bounded attempts for transient failures.
- Add metrics (`cache_hit_rate`, `scrape_time_ms`, `error_rate`) for safe operation.
- If you deploy multiple workers, switch to Redis cache.