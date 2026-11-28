#!/usr/bin/env python3
"""Crawler and reporting tool for hematitegold.com.

The site renders its product catalogue progressively, so the crawler uses
Playwright for discovery and product pages. It stores an append-only history
in SQLite and emits CSV/JSON/HTML reports for later analysis.

Examples:
  python hematite_crawler.py crawl --limit 20
  python hematite_crawler.py crawl --output-dir outputs/hematite
  python hematite_crawler.py report --output-dir outputs/hematite
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import html
import json
import logging
import re
import sqlite3
import sys
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

if TYPE_CHECKING:
    from playwright.async_api import Browser, BrowserContext, Page


BASE_URL = "https://hematitegold.com/"
CATALOG_URL = urljoin(BASE_URL, "/product/all")
PRODUCT_SITEMAP_URL = urljoin(BASE_URL, "/products.xml")
DEFAULT_OUTPUT = Path("outputs/hematite")
LOG = logging.getLogger("hematite_crawler")


def normalize_digits(value: str | None) -> str | None:
    if value is None:
        return None
    trans = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٬٫", "01234567890123456789,." )
    return value.translate(trans)


def parse_int(value: str | None) -> int | None:
    if not value:
        return None
    value = normalize_digits(value)
    value = re.sub(r"[^0-9-]", "", value or "")
    return int(value) if value and value not in {"-"} else None


def parse_float(value: str | None) -> float | None:
    if not value:
        return None
    value = normalize_digits(value).replace(",", ".")
    match = re.search(r"\d+(?:\.\d+)?", value)
    return float(match.group(0)) if match else None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def compact_text(value: str | None) -> str | None:
    if value is None:
        return None
    return re.sub(r"\s+", " ", value).strip() or None


def product_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.netloc and parsed.netloc != urlparse(BASE_URL).netloc:
        return False
    path = parsed.path.rstrip("/")
    if not path.startswith("/product/"):
        return False
    tail = path.removeprefix("/product/")
    return bool(tail) and not any(tail == x or tail.startswith(x + "/") for x in ("all", "cat", "moreproducts"))


@dataclass
class ProductRecord:
    url: str
    fetched_at: str
    run_id: str | None = None
    name: str | None = None
    code: str | None = None
    internal_product_id: str | None = None
    category: str | None = None
    price_toman: int | None = None
    old_price_toman: int | None = None
    gold_price_toman: int | None = None
    discount_percent: float | None = None
    availability: str | None = None
    status_text: str | None = None
    sold_count: int | None = None
    stock_count: int | None = None
    stock_signal: str | None = None
    selected_weight_g: float | None = None
    selected_variant_id: str | None = None
    pricing_alignment_source: str | None = None
    pricing_components: dict[str, Any] = field(default_factory=dict)
    weight_options: list[dict[str, Any]] = field(default_factory=list)
    attributes: dict[str, str] = field(default_factory=dict)
    rating: float | None = None
    review_count: int | None = None
    description: str | None = None
    images: list[str] = field(default_factory=list)
    raw_text: str | None = None
    error: str | None = None


DB_COLUMNS = [
    "url", "fetched_at", "run_id", "name", "code", "internal_product_id", "category",
    "price_toman", "old_price_toman", "gold_price_toman", "discount_percent",
    "availability", "status_text", "sold_count", "stock_count", "stock_signal",
    "selected_weight_g", "selected_variant_id", "pricing_alignment_source", "pricing_components_json",
    "weight_options_json", "attributes_json", "rating",
    "review_count", "description", "images_json", "raw_text", "error",
]


def init_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS product_snapshots (
            snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            run_id TEXT,
            name TEXT, code TEXT, internal_product_id TEXT, category TEXT,
            price_toman INTEGER, old_price_toman INTEGER, gold_price_toman INTEGER,
            discount_percent REAL, availability TEXT, status_text TEXT,
            sold_count INTEGER, stock_count INTEGER, stock_signal TEXT,
            selected_weight_g REAL, selected_variant_id TEXT, pricing_alignment_source TEXT,
            pricing_components_json TEXT, weight_options_json TEXT, attributes_json TEXT,
            rating REAL, review_count INTEGER, description TEXT, images_json TEXT,
            raw_text TEXT, error TEXT
        )"""
    )
    existing = {row[1] for row in conn.execute("PRAGMA table_info(product_snapshots)")}
    for name, sql_type in (("run_id", "TEXT"), ("selected_variant_id", "TEXT"),
                           ("pricing_alignment_source", "TEXT"), ("pricing_components_json", "TEXT")):
        if name not in existing:
            conn.execute(f"ALTER TABLE product_snapshots ADD COLUMN {name} {sql_type}")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS hematite_crawl_runs (
            run_id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
            status TEXT NOT NULL, discovered_urls INTEGER, valid_products INTEGER,
            failed_products INTEGER, parser_version TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS hematite_variant_snapshots (
            run_id TEXT NOT NULL, product_id TEXT NOT NULL, variant_id TEXT NOT NULL,
            observed_at TEXT NOT NULL, url TEXT NOT NULL, weight_g REAL,
            weight_unit_raw TEXT, final_price_toman INTEGER,
            site_gold_price_toman_per_g INTEGER, declared_wage_percent REAL,
            component_cost_toman INTEGER, selected_by_price_match INTEGER NOT NULL,
            pricing_valid INTEGER NOT NULL, pricing_exclusion_reason TEXT,
            attributes_json TEXT,
            PRIMARY KEY(run_id,product_id,variant_id)
        );
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_snapshots_url_time ON product_snapshots(url, fetched_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_snapshots_sold ON product_snapshots(sold_count)")
    conn.commit()
    return conn


def record_values(record: ProductRecord) -> tuple[Any, ...]:
    data = asdict(record)
    data["weight_options_json"] = json.dumps(data.pop("weight_options"), ensure_ascii=False)
    data["pricing_components_json"] = json.dumps(data.pop("pricing_components"), ensure_ascii=False)
    data["attributes_json"] = json.dumps(data.pop("attributes"), ensure_ascii=False)
    data["images_json"] = json.dumps(data.pop("images"), ensure_ascii=False)
    return tuple(data[column] for column in DB_COLUMNS)


def save_records(conn: sqlite3.Connection, records: Iterable[ProductRecord]) -> None:
    records = list(records)
    placeholders = ",".join("?" for _ in DB_COLUMNS)
    conn.executemany(
        f"INSERT INTO product_snapshots ({','.join(DB_COLUMNS)}) VALUES ({placeholders})",
        [record_values(r) for r in records],
    )
    variant_rows = []
    for record in records:
        product_id = record.internal_product_id or record.code or record.url
        for option in record.weight_options:
            variant_id = str(option.get("variant_id") or f"weight-{option.get('weight_g')}")
            valid = all(option.get(k) is not None for k in ("weight_g", "price_toman")) and record.gold_price_toman is not None
            variant_rows.append((record.run_id or "legacy", product_id, variant_id, record.fetched_at, record.url,
                                 option.get("weight_g"), "gr", option.get("price_toman"), record.gold_price_toman,
                                 record.pricing_components.get("wage_percent"),
                                 record.pricing_components.get("extra_price_toman"), int(bool(option.get("selected"))),
                                 int(valid), None if valid else "required_aligned_fields_missing",
                                 json.dumps(option, ensure_ascii=False, separators=(",", ":"))))
    conn.executemany("INSERT OR REPLACE INTO hematite_variant_snapshots VALUES (" + ",".join("?" * 15) + ")",
                     variant_rows)
    conn.commit()


def align_hematite_pricing(record: ProductRecord, *, wage: float | None, benefit_factor: float | None,
                            tax_factor: float | None, extra_price: float | None) -> None:
    """Rebuild the site's published price for every weight and identify its selected variant."""
    record.pricing_components = {"wage_percent": wage, "benefit_factor": benefit_factor,
                                 "tax_factor": tax_factor, "extra_price_toman": extra_price}
    if not record.gold_price_toman or wage is None or benefit_factor is None or tax_factor is None:
        return
    matches = []
    for option in record.weight_options:
        weight = option.get("weight_g")
        if not weight:
            continue
        base = weight * record.gold_price_toman
        wage_cost = base * wage / 100
        profit = (base + wage_cost) * (benefit_factor - 1)
        # Hematite applies VAT to wage, profit and published accessories.
        tax = (wage_cost + profit + (extra_price or 0)) * tax_factor
        total = round(base + wage_cost + profit + tax + (extra_price or 0))
        option.update({"price_toman": total, "gold_price_toman": record.gold_price_toman,
                       "wage_percent": wage, "base_gold_toman": round(base),
                       "wage_cost_toman": round(wage_cost), "profit_toman": round(profit),
                       "tax_toman": round(tax), "extra_price_toman": round(extra_price or 0)})
        if record.price_toman and abs(total - record.price_toman) <= max(2, record.price_toman * 0.00001):
            matches.append(option)
    if len(matches) == 1:
        for option in record.weight_options:
            option["selected"] = option is matches[0]
        record.selected_weight_g = matches[0]["weight_g"]
        record.selected_variant_id = matches[0].get("variant_id")
        record.pricing_alignment_source = "published_price_matches_site_formula"


async def attr(locator, name: str) -> str | None:
    try:
        return await locator.get_attribute(name)
    except Exception:
        return None


async def text(locator) -> str | None:
    try:
        return compact_text(await locator.inner_text())
    except Exception:
        return None


async def first_text(page: Page, selectors: list[str]) -> str | None:
    for selector in selectors:
        loc = page.locator(selector).first
        if await loc.count():
            value = await text(loc)
            if value:
                return value
    return None


async def meta_content(page: Page, name: str) -> str | None:
    return await attr(page.locator(f'meta[name="{name}"]').first, "content")


async def collect_product_links(page: Page, max_load_more: int = 1000) -> list[str]:
    await page.goto(CATALOG_URL, wait_until="domcontentloaded", timeout=90_000)
    try:
        await page.locator("h1").first.wait_for(state="visible", timeout=30_000)
    except Exception:
        LOG.warning("Catalog heading did not appear; continuing with current page")
    await page.wait_for_timeout(1_500)

    seen: set[str] = set()

    async def harvest() -> int:
        hrefs = await page.locator('a[href*="/product/"]').evaluate_all(
            "els => els.map(e => e.href).filter(Boolean)"
        )
        before = len(seen)
        for href in hrefs:
            href = href.split("#", 1)[0]
            if product_url(href):
                seen.add(href)
        return len(seen) - before

    await harvest()
    for click_number in range(max_load_more):
        button = page.get_by_role("button", name=re.compile("مشاهده بیشتر"))
        if not await button.count() or not await button.first.is_visible():
            break
        before_count = len(seen)
        try:
            await button.first.click(timeout=10_000)
        except Exception as exc:
            LOG.warning("Could not click load-more on iteration %s: %s", click_number + 1, exc)
            break
        await page.wait_for_timeout(600)
        added = await harvest()
        if (click_number + 1) % 10 == 0 or added == 0:
            LOG.info("Catalogue loading: %s links discovered; last batch +%s", len(seen), added)
        if len(seen) == before_count:
            break
    return sorted(seen)


async def extract_product(page: Page, url: str, run_id: str | None = None) -> ProductRecord:
    fetched_at = now_iso()
    record = ProductRecord(url=url, fetched_at=fetched_at, run_id=run_id)
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=90_000)
        try:
            await page.locator("#pdp-card").wait_for(state="attached", timeout=25_000)
        except Exception:
            LOG.warning("Product card not found quickly: %s", url)
        await page.wait_for_timeout(250)

        body = await text(page.locator("body")) or ""
        card = page.locator("#pdp-card").first
        form_data = page.locator("#pdp-card-form-data").first
        record.raw_text = body
        record.name = await first_text(page, ["#pdp-card h1", "h1"])

        title_text = await first_text(page, [".pdp-title"])
        code_match = re.search(r"کد\s*[:：]\s*([\w-]+)", title_text or body)
        record.code = code_match.group(1) if code_match else await attr(form_data, "data-model")
        record.internal_product_id = await attr(card, "data-product-id") or await attr(form_data, "data-product-id")

        category_links = await page.locator('a[href*="/product/cat/"]').all_text_contents()
        record.category = compact_text(category_links[-1]) if category_links else None

        record.price_toman = parse_int(await meta_content(page, "product_price"))
        record.old_price_toman = parse_int(await meta_content(page, "product_old_price"))
        record.availability = await meta_content(page, "availability")
        record.status_text = await attr(page.locator("#pdp-price").first, "data-status")
        record.status_text = record.status_text or await first_text(page, ["#productstatus"])

        gold_price = await first_text(page, ['p:has-text("قیمت طلا:")', ".gold-price"])
        record.gold_price_toman = parse_int(await attr(card, "data-pricenumber")) or parse_int(gold_price)

        off = await first_text(page, [".off-badge"])
        record.discount_percent = parse_float(off)

        sold_match = re.search(
            r"(?:بیش از|بیشتر از|حدود)\s*([۰-۹0-9٬,\s]+)\s*عدد\s*(?:به\s*)?فروش",
            body,
            flags=re.IGNORECASE,
        )
        record.sold_count = parse_int(sold_match.group(1)) if sold_match else None

        # Capture explicit numerical inventory if the site exposes it. Otherwise
        # retain the visible availability/status signal without inventing a count.
        stock_texts: list[str] = []
        stock_nodes = page.locator('[data-stock], [data-quantity], [data-inventory], [class*="stock"], [class*="inventory"]')
        for node in await stock_nodes.all():
            value = await text(node)
            if value:
                stock_texts.append(value)
            for name in ("data-stock", "data-quantity", "data-inventory"):
                value = await attr(node, name)
                if value:
                    stock_texts.append(value)
        stock_text = " ".join(stock_texts)
        stock_patterns = [
            r"(?:موجودی|باقی\s*مانده|باقی|مانده)\s*[:：]?\s*([۰-۹0-9٬,]+)",
            r"([۰-۹0-9٬,]+)\s*(?:عدد|مورد)?\s*(?:در\s*)?(?:انبار|موجودی|باقی\s*مانده)",
            r"(?:تنها|فقط)\s*([۰-۹0-9٬,]+)\s*(?:عدد|مورد)?\s*(?:باقی|مانده|موجود)",
        ]
        for pattern in stock_patterns:
            match = re.search(pattern, stock_text or body, flags=re.IGNORECASE)
            if match:
                record.stock_count = parse_int(match.group(1))
                break
        record.stock_signal = record.availability or record.status_text

        selected_weight = await first_text(page, ["#weightDisplay"])
        record.selected_weight_g = parse_float(selected_weight)
        weight_items = page.locator("#weightDropdown li")
        for item in await weight_items.all():
            item_text = await text(item)
            weight = parse_float(await attr(item, "data-weight") or item_text)
            if weight is not None:
                record.weight_options.append({
                    "weight_g": weight,
                    "variant_id": await attr(item, "data-vid"),
                    "label": item_text,
                    "selected": "active" in (await attr(item, "class") or "").split(),
                })

        for item in await page.locator(".pdp-details-mini li").all():
            key = await text(item.locator(".key").first)
            value = await text(item.locator(".value").first)
            if key and value:
                record.attributes[key] = value
        align_hematite_pricing(
            record,
            wage=parse_float(await attr(card, "data-wage")) or parse_float(record.attributes.get("اجرت")),
            benefit_factor=parse_float(await attr(card, "data-benefitfactor")),
            tax_factor=parse_float(await attr(card, "data-taxfactor")),
            extra_price=parse_float(await attr(card, "data-extraprice")) or 0,
        )

        rating = await first_text(page, [".pdp-rating .rating", ".rating"])
        record.rating = parse_float(rating)
        comments = await first_text(page, [".pdp-rating .comments", ".comments"])
        record.review_count = parse_int(comments)
        record.description = await meta_content(page, "description") or await first_text(page, [".product-description"])

        image_nodes = page.locator('img[src*="statics.hematitegold.com/uploads/products"], a[href*="statics.hematitegold.com/uploads/products"]')
        image_urls: set[str] = set()
        for node in await image_nodes.all():
            src = await attr(node, "src") or await attr(node, "href")
            if src:
                image_urls.add(urljoin(BASE_URL, src))
        record.images = sorted(image_urls)
    except Exception as exc:
        record.error = f"{type(exc).__name__}: {exc}"
        LOG.exception("Failed product: %s", url)
    return record


async def crawl(args: argparse.Namespace) -> None:
    try:
        from playwright.async_api import async_playwright
    except ModuleNotFoundError as exc:
        raise SystemExit("Playwright نصب نیست. ابتدا `pip install -r requirements.txt` و سپس `playwright install chromium` را اجرا کنید.") from exc

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    db_path = Path(args.db_path) if args.db_path else output_dir / "hematite.sqlite3"
    conn = init_db(db_path)
    run_id = args.run_id or f"hematite-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
    conn.execute("INSERT OR REPLACE INTO hematite_crawl_runs VALUES (?,?,NULL,'partial',NULL,0,0,'pricing-alignment-v2')",
                 (run_id, now_iso()))
    conn.commit()

    async with async_playwright() as pw:
        launch_options: dict[str, Any] = {"headless": not args.headful}
        if args.browser_channel:
            launch_options["channel"] = args.browser_channel
        browser: Browser = await pw.chromium.launch(**launch_options)
        context: BrowserContext = await browser.new_context(
            user_agent=args.user_agent,
            locale="fa-IR",
            viewport={"width": 1440, "height": 1000},
        )
        discovery_page = await context.new_page()
        links = await collect_product_links(discovery_page, max_load_more=args.max_load_more)
        if args.limit:
            links = links[: args.limit]
        conn.execute("UPDATE hematite_crawl_runs SET discovered_urls=? WHERE run_id=?", (len(links), run_id))
        conn.commit()
        catalog = {"crawled_at": now_iso(), "catalog_url": CATALOG_URL, "count": len(links), "urls": links}
        (output_dir / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
        await discovery_page.close()
        LOG.info("Starting product crawl for %s URLs", len(links))

        queue: asyncio.Queue[str] = asyncio.Queue()
        for link in links:
            queue.put_nowait(link)
        write_lock = asyncio.Lock()
        completed = 0

        async def worker(worker_number: int) -> None:
            nonlocal completed
            page = await context.new_page()
            try:
                while True:
                    try:
                        link = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    try:
                        await asyncio.sleep(max(0.0, args.delay))
                        record = await extract_product(page, link, run_id)
                        async with write_lock:
                            save_records(conn, [record])
                            completed += 1
                            if completed % 25 == 0 or completed == len(links):
                                LOG.info("Products scraped: %s/%s", completed, len(links))
                    finally:
                        queue.task_done()
            finally:
                await page.close()

        await asyncio.gather(*(worker(i) for i in range(max(1, args.concurrency))))
        await context.close()
        await browser.close()
    conn.close()
    export_reports(output_dir, top_n=args.top_n, db_path=db_path)
    LOG.info("Done. Reports written to %s", output_dir)


def soup_text(node) -> str | None:
    return compact_text(node.get_text(" ", strip=True)) if node else None


def soup_attr(node, name: str) -> str | None:
    return node.get(name) if node else None


def extract_product_html(url: str, html_text: str, run_id: str | None = None) -> ProductRecord:
    from bs4 import BeautifulSoup

    record = ProductRecord(url=url, fetched_at=now_iso(), run_id=run_id)
    try:
        soup = BeautifulSoup(html_text, "lxml")
        card = soup.select_one("#pdp-card")
        form_data = soup.select_one("#pdp-card-form-data")
        card_text = soup_text(card) or ""
        body_text = soup_text(soup.body) or ""
        record.raw_text = card_text
        record.name = soup_text(soup.select_one("#pdp-card h1") or soup.select_one("h1"))

        title_text = soup_text(soup.select_one(".pdp-title")) or card_text
        code_match = re.search(r"کد\s*[:：]\s*([\w-]+)", title_text)
        record.code = code_match.group(1) if code_match else soup_attr(form_data, "data-model")
        record.internal_product_id = soup_attr(card, "data-product-id") or soup_attr(form_data, "data-product-id")

        category_links = soup.select('a[href*="/product/cat/"]')
        record.category = soup_text(category_links[-1]) if category_links else None

        def meta(name: str) -> str | None:
            return soup_attr(soup.select_one(f'meta[name="{name}"]'), "content")

        record.price_toman = parse_int(meta("product_price"))
        record.old_price_toman = parse_int(meta("product_old_price"))
        if record.price_toman is not None and record.price_toman <= 0:
            record.price_toman = None
        if record.old_price_toman is not None and record.old_price_toman <= 0:
            record.old_price_toman = None
        record.availability = meta("availability")
        record.status_text = soup_attr(soup.select_one("#pdp-price"), "data-status") or soup_text(soup.select_one("#productstatus"))
        gold_match = re.search(r"قیمت طلا\s*[:：]\s*([۰-۹0-9٬,]+)\s*تومان", body_text)
        record.gold_price_toman = parse_int(soup_attr(card, "data-pricenumber")) or (parse_int(gold_match.group(1)) if gold_match else None)
        record.discount_percent = parse_float(soup_text(soup.select_one(".off-badge")))

        sold_match = re.search(
            r"(?:بیش از|بیشتر از|حدود)\s*([۰-۹0-9٬,\s]+)\s*عدد\s*(?:به\s*)?فروش",
            card_text or body_text,
            flags=re.IGNORECASE,
        )
        record.sold_count = parse_int(sold_match.group(1)) if sold_match else None

        stock_nodes = soup.select('[data-stock], [data-quantity], [data-inventory], [class*="stock"], [class*="inventory"]')
        stock_parts: list[str] = []
        for node in stock_nodes:
            value = soup_text(node)
            if value:
                stock_parts.append(value)
            for key in ("data-stock", "data-quantity", "data-inventory"):
                value = soup_attr(node, key)
                if value:
                    stock_parts.append(value)
        stock_text = " ".join(stock_parts)
        stock_patterns = [
            r"(?:موجودی|باقی\s*مانده|باقی|مانده)\s*[:：]?\s*([۰-۹0-9٬,]+)",
            r"([۰-۹0-9٬,]+)\s*(?:عدد|مورد)?\s*(?:در\s*)?(?:انبار|موجودی|باقی\s*مانده)",
            r"(?:تنها|فقط)\s*([۰-۹0-9٬,]+)\s*(?:عدد|مورد)?\s*(?:باقی|مانده|موجود)",
        ]
        for pattern in stock_patterns:
            match = re.search(pattern, stock_text or card_text, flags=re.IGNORECASE)
            if match:
                record.stock_count = parse_int(match.group(1))
                break
        record.stock_signal = record.availability or record.status_text

        record.selected_weight_g = parse_float(soup_text(soup.select_one("#weightDisplay")))
        for item in soup.select("#weightDropdown li"):
            item_text = soup_text(item)
            weight = parse_float(soup_attr(item, "data-weight") or item_text)
            if weight is not None:
                record.weight_options.append({
                    "weight_g": weight,
                    "variant_id": soup_attr(item, "data-vid"),
                    "label": item_text,
                    "selected": "active" in (item.get("class") or []),
                })

        for item in soup.select(".pdp-details-mini li"):
            key = soup_text(item.select_one(".key"))
            value = soup_text(item.select_one(".value"))
            if key and value:
                record.attributes[key] = value
        align_hematite_pricing(
            record,
            wage=parse_float(soup_attr(card, "data-wage")) or parse_float(record.attributes.get("اجرت")),
            benefit_factor=parse_float(soup_attr(card, "data-benefitfactor")),
            tax_factor=parse_float(soup_attr(card, "data-taxfactor")),
            extra_price=parse_float(soup_attr(card, "data-extraprice")) or 0,
        )

        record.rating = parse_float(soup_text(soup.select_one(".pdp-rating .rating") or soup.select_one(".rating")))
        record.review_count = parse_int(soup_text(soup.select_one(".pdp-rating .comments") or soup.select_one(".comments")))
        record.description = meta("description") or soup_text(soup.select_one(".product-description"))
        image_urls: set[str] = set()
        for node in soup.select('img[src*="statics.hematitegold.com/uploads/products"], a[href*="statics.hematitegold.com/uploads/products"]'):
            src = soup_attr(node, "src") or soup_attr(node, "href")
            if src:
                image_urls.add(urljoin(BASE_URL, src))
        record.images = sorted(image_urls)
        if not record.name and not card:
            record.error = "Product card not found in HTML"
    except Exception as exc:
        record.error = f"{type(exc).__name__}: {exc}"
        LOG.exception("Failed parsing product: %s", url)
    return record


async def crawl_http(args: argparse.Namespace) -> None:
    try:
        import httpx
        from bs4 import BeautifulSoup
    except ModuleNotFoundError as exc:
        raise SystemExit("وابستگی‌های HTTP نصب نیستند. `pip install -r requirements.txt` را اجرا کنید.") from exc

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    db_path = Path(args.db_path) if args.db_path else output_dir / "hematite.sqlite3"
    conn = init_db(db_path)
    run_id = args.run_id or f"hematite-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
    conn.execute("INSERT OR REPLACE INTO hematite_crawl_runs VALUES (?,?,NULL,'partial',NULL,0,0,'pricing-alignment-v2')",
                 (run_id, now_iso()))
    conn.commit()
    headers = {"User-Agent": args.user_agent, "Accept-Language": "fa-IR,fa;q=0.9,en;q=0.5"}
    limits = httpx.Limits(max_connections=max(2, args.concurrency + 2), max_keepalive_connections=max(2, args.concurrency))
    timeout = httpx.Timeout(90.0, connect=30.0)

    async with httpx.AsyncClient(headers=headers, follow_redirects=True, limits=limits, timeout=timeout) as client:
        response = await client.get(PRODUCT_SITEMAP_URL)
        response.raise_for_status()
        sitemap = BeautifulSoup(response.text, "xml")
        links = []
        for loc in sitemap.find_all("loc"):
            href = compact_text(loc.get_text())
            if href and product_url(href):
                links.append(href)
        links = list(dict.fromkeys(links))
        discovered_count = len(links)
        if not args.fresh:
            if args.run_id:
                completed_urls = {row[0] for row in conn.execute(
                    "SELECT DISTINCT url FROM product_snapshots WHERE run_id=? AND error IS NULL", (run_id,))}
            else:
                completed_urls = {row[0] for row in conn.execute(
                    "SELECT DISTINCT url FROM product_snapshots WHERE error IS NULL")}
            if completed_urls:
                links = [link for link in links if link not in completed_urls]
                LOG.info("Resume mode: skipped %s previously completed URLs", len(completed_urls))
        if args.limit:
            links = links[: args.limit]
        conn.execute("UPDATE hematite_crawl_runs SET discovered_urls=? WHERE run_id=?", (discovered_count, run_id))
        conn.commit()
        catalog = {"crawled_at": now_iso(), "catalog_url": PRODUCT_SITEMAP_URL, "count": len(links), "urls": links}
        (output_dir / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
        LOG.info("Starting HTTP crawl for %s product URLs", len(links))

        queue: asyncio.Queue[str] = asyncio.Queue()
        for link in links:
            queue.put_nowait(link)
        write_lock = asyncio.Lock()
        pending: list[ProductRecord] = []
        completed = 0

        async def fetch_with_retries(url: str) -> str:
            last_error: Exception | None = None
            for attempt in range(1, args.retries + 1):
                try:
                    response = await client.get(url)
                    if response.status_code == 429 or response.status_code >= 500:
                        retry_after = parse_int(response.headers.get("Retry-After"))
                        await asyncio.sleep(float(retry_after or min(30, 2 ** attempt)))
                        continue
                    response.raise_for_status()
                    return response.text
                except Exception as exc:
                    last_error = exc
                    await asyncio.sleep(min(30, 2 ** attempt))
            raise RuntimeError(f"fetch failed after {args.retries} attempts: {last_error}")

        async def worker(worker_number: int) -> None:
            nonlocal completed
            while True:
                try:
                    link = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    await asyncio.sleep(max(0.0, args.delay))
                    try:
                        page_html = await fetch_with_retries(link)
                        record = extract_product_html(link, page_html, run_id)
                    except Exception as exc:
                        record = ProductRecord(url=link, fetched_at=now_iso(), run_id=run_id,
                                               error=f"{type(exc).__name__}: {exc}")
                    async with write_lock:
                        pending.append(record)
                        completed += 1
                        if len(pending) >= 20:
                            save_records(conn, pending)
                            pending.clear()
                        if completed % 50 == 0 or completed == len(links):
                            LOG.info("Products scraped: %s/%s", completed, len(links))
                finally:
                    queue.task_done()

        await asyncio.gather(*(worker(i) for i in range(max(1, args.concurrency))))
        if pending:
            save_records(conn, pending)
            pending.clear()
    stats = conn.execute("SELECT COUNT(*),SUM(error IS NULL),SUM(error IS NOT NULL) FROM product_snapshots WHERE run_id=?", (run_id,)).fetchone()
    conn.execute("UPDATE hematite_crawl_runs SET finished_at=?,status=?,valid_products=?,failed_products=? WHERE run_id=?",
                 (now_iso(), "complete" if not stats[2] else "partial", stats[1] or 0, stats[2] or 0, run_id))
    conn.commit()
    conn.close()
    export_reports(output_dir, top_n=args.top_n, db_path=db_path)
    LOG.info("Done. Reports written to %s", output_dir)


def json_load(value: str | None, default: Any) -> Any:
    try:
        return json.loads(value) if value else default
    except json.JSONDecodeError:
        return default


def latest_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """SELECT p.* FROM product_snapshots p
           JOIN (SELECT url, MAX(snapshot_id) AS max_id FROM product_snapshots GROUP BY url) latest
           ON latest.max_id = p.snapshot_id
           ORDER BY COALESCE(p.sold_count, -1) DESC, p.name"""
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["weight_options"] = json_load(item.pop("weight_options_json"), [])
        item["attributes"] = json_load(item.pop("attributes_json"), {})
        item["images"] = json_load(item.pop("images_json"), [])
        item.pop("snapshot_id", None)
        result.append(item)
    return result


def csv_value(value: Any) -> Any:
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return value


def write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8-sig")
        return
    columns = columns or list(rows[0].keys())
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({key: csv_value(row.get(key)) for key in columns})


def export_reports(output_dir: Path, top_n: int = 100, db_path: Path | None = None) -> None:
    db_path = db_path or (output_dir / "hematite.sqlite3")
    if not db_path.exists():
        raise FileNotFoundError(db_path)
    conn = init_db(db_path)
    rows = latest_rows(conn)
    conn.row_factory = sqlite3.Row

    flat_columns = [
        "url", "fetched_at", "name", "code", "internal_product_id", "category",
        "price_toman", "old_price_toman", "gold_price_toman", "discount_percent",
        "availability", "status_text", "sold_count", "stock_count", "stock_signal",
        "selected_weight_g", "rating", "review_count", "description", "error",
        "weight_options", "attributes", "images",
    ]
    write_csv(output_dir / "products_latest.csv", rows, flat_columns)
    write_csv(output_dir / "top_sellers.csv", [r for r in rows if r.get("sold_count") is not None][:top_n], flat_columns)
    in_stock_sellers = [r for r in rows if r.get("sold_count") is not None and str(r.get("availability") or "").lower() == "instock"]
    write_csv(output_dir / "top_sellers_in_stock.csv", in_stock_sellers[:top_n], flat_columns)
    jewelry_sellers = [r for r in in_stock_sellers if r.get("category") != "شمش"]
    write_csv(output_dir / "top_jewelry_sellers_in_stock.csv", jewelry_sellers[:top_n], flat_columns)
    write_csv(
        output_dir / "sold_and_remaining_stock.csv",
        [r for r in rows if r.get("sold_count") is not None and r.get("stock_count") is not None],
        ["url", "name", "code", "category", "sold_count", "stock_count", "availability", "status_text", "price_toman", "weight_options", "fetched_at"],
    )

    variant_rows: list[dict[str, Any]] = []
    for row in rows:
        for option in row.get("weight_options", []):
            variant_rows.append({
                "url": row.get("url"), "name": row.get("name"), "code": row.get("code"),
                "category": row.get("category"), "price_toman": row.get("price_toman"),
                "sold_count": row.get("sold_count"), "stock_count": row.get("stock_count"),
                "availability": row.get("availability"), "status_text": row.get("status_text"),
                "weight_g": option.get("weight_g"), "variant_id": option.get("variant_id"),
                "variant_label": option.get("label"), "selected": option.get("selected"),
                "fetched_at": row.get("fetched_at"),
            })
    write_csv(output_dir / "product_variants.csv", variant_rows)

    category_rank: dict[str, int] = {}
    ranked_by_category: list[dict[str, Any]] = []
    for row in [r for r in rows if r.get("sold_count") is not None and r.get("category") != "شمش"]:
        category = row.get("category") or "نامشخص"
        category_rank[category] = category_rank.get(category, 0) + 1
        if category_rank[category] <= 25:
            ranked_by_category.append({"category_rank": category_rank[category], **row})
    write_csv(output_dir / "top_designs_by_category.csv", ranked_by_category, ["category_rank", *flat_columns])
    write_csv(
        output_dir / "inventory_status.csv",
        [r for r in rows if r.get("stock_count") is not None or r.get("stock_signal")],
        ["url", "name", "code", "category", "stock_count", "stock_signal", "availability", "status_text", "sold_count", "fetched_at"],
    )

    category_map: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        category_map.setdefault(row.get("category") or "نامشخص", []).append(row)
    category_rows = []
    for category, items in sorted(category_map.items()):
        prices = [r["price_toman"] for r in items if r.get("price_toman") is not None]
        weights = []
        for row in items:
            if row.get("selected_weight_g") is not None:
                weights.append(row["selected_weight_g"])
                continue
            option_weights = [option.get("weight_g") for option in row.get("weight_options", []) if option.get("weight_g") is not None]
            if option_weights:
                weights.append(sum(option_weights) / len(option_weights))
        sold = [r["sold_count"] for r in items if r.get("sold_count") is not None]
        category_rows.append({
            "category": category,
            "product_count": len(items),
            "known_sold_sum": sum(sold) if sold else None,
            "known_sold_avg": round(sum(sold) / len(sold), 2) if sold else None,
            "avg_price_toman": round(sum(prices) / len(prices)) if prices else None,
            "avg_weight_g": round(sum(weights) / len(weights), 4) if weights else None,
            "in_stock_or_ready": sum(1 for r in items if str(r.get("stock_signal") or "").lower() in {"instock", "آماده ارسال"}),
        })
    write_csv(output_dir / "category_summary.csv", category_rows)

    snapshots = conn.execute(
        """SELECT p.* FROM product_snapshots p
           JOIN (SELECT url, MAX(snapshot_id) AS max_id FROM product_snapshots GROUP BY url) latest ON latest.max_id=p.snapshot_id
           JOIN (SELECT url, MAX(snapshot_id) AS previous_id FROM product_snapshots WHERE snapshot_id NOT IN
                (SELECT MAX(snapshot_id) FROM product_snapshots GROUP BY url) GROUP BY url) prev ON prev.url=p.url
           ORDER BY p.name"""
    ).fetchall()
    change_rows = []
    for latest in snapshots:
        previous = conn.execute("SELECT * FROM product_snapshots WHERE url=? AND snapshot_id<? ORDER BY snapshot_id DESC LIMIT 1", (latest["url"], latest["snapshot_id"])).fetchone()
        if not previous:
            continue
        change_rows.append({
            "url": latest["url"], "name": latest["name"], "code": latest["code"],
            "latest_fetched_at": latest["fetched_at"], "previous_fetched_at": previous["fetched_at"],
            "price_change_toman": (latest["price_toman"] - previous["price_toman"]) if latest["price_toman"] is not None and previous["price_toman"] is not None else None,
            "sold_change": (latest["sold_count"] - previous["sold_count"]) if latest["sold_count"] is not None and previous["sold_count"] is not None else None,
            "stock_change": (latest["stock_count"] - previous["stock_count"]) if latest["stock_count"] is not None and previous["stock_count"] is not None else None,
            "latest_status": latest["status_text"], "previous_status": previous["status_text"],
        })
    write_csv(output_dir / "snapshot_changes.csv", change_rows)

    conn.close()
    summary = {
        "generated_at": now_iso(),
        "product_count": len(rows),
        "known_sold_count": sum(1 for r in rows if r.get("sold_count") is not None),
        "known_stock_count": sum(1 for r in rows if r.get("stock_count") is not None),
        "in_stock_or_ready_count": sum(1 for r in rows if str(r.get("stock_signal") or "").lower() in {"instock", "آماده ارسال"}),
        "error_count": sum(1 for r in rows if r.get("error")),
        "top_sellers": [{"name": r.get("name"), "code": r.get("code"), "sold_count": r.get("sold_count")} for r in rows if r.get("sold_count") is not None][:10],
    }
    (output_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    write_html_report(output_dir / "report.html", summary, category_rows, rows[:top_n])


def write_html_report(path: Path, summary: dict[str, Any], category_rows: list[dict[str, Any]], top_rows: list[dict[str, Any]]) -> None:
    def cell(value: Any) -> str:
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False)
        return html.escape("" if value is None else str(value))

    top_headers = ["name", "code", "category", "sold_count", "price_toman", "stock_signal"]
    cat_headers = ["category", "product_count", "known_sold_sum", "known_sold_avg", "avg_price_toman", "avg_weight_g"]
    top_table = "<table><thead><tr>" + "".join(f"<th>{html.escape(h)}</th>" for h in top_headers) + "</tr></thead><tbody>"
    for row in top_rows:
        top_table += "<tr>" + "".join(f"<td>{cell(row.get(h))}</td>" for h in top_headers) + "</tr>"
    top_table += "</tbody></table>"
    cat_table = "<table><thead><tr>" + "".join(f"<th>{html.escape(h)}</th>" for h in cat_headers) + "</tr></thead><tbody>"
    for row in category_rows:
        cat_table += "<tr>" + "".join(f"<td>{cell(row.get(h))}</td>" for h in cat_headers) + "</tr>"
    cat_table += "</tbody></table>"
    cards = "".join(f"<div class='card'><b>{html.escape(str(k))}</b><span>{cell(v)}</span></div>" for k, v in summary.items() if k != "top_sellers")
    content = f"""<!doctype html><html lang='fa' dir='rtl'><meta charset='utf-8'><title>گزارش هماتیت گلد</title>
    <style>body{{font-family:Tahoma,Arial,sans-serif;background:#f7f7f7;color:#222;margin:2rem}}h1{{color:#7b4b00}}.cards{{display:flex;flex-wrap:wrap;gap:.7rem}}.card{{background:white;border:1px solid #ddd;border-radius:8px;padding:.8rem 1rem;min-width:150px}}.card span{{display:block;margin-top:.4rem;font-size:1.1rem}}table{{border-collapse:collapse;background:white;width:100%;margin:1rem 0;font-size:.9rem}}th,td{{border:1px solid #ddd;padding:.5rem;text-align:right}}th{{background:#ead7b0}}section{{margin-top:2rem}}</style>
    <h1>گزارش محصولات هماتیت گلد</h1><p>زمان تولید: {cell(summary['generated_at'])}</p><div class='cards'>{cards}</div>
    <section><h2>پرفروش‌ترین محصولات بر اساس عدد تجمعی اعلام‌شده</h2>{top_table}</section>
    <section><h2>خلاصه دسته‌بندی</h2>{cat_table}</section></html>"""
    path.write_text(content, encoding="utf-8")


def robots_allowed(url: str, user_agent: str) -> bool:
    robots_url = urljoin(BASE_URL, "/robots.txt")
    parser = RobotFileParser(robots_url)
    try:
        parser.read()
        allowed = parser.can_fetch(user_agent, url)
        if not allowed:
            LOG.error("robots.txt disallows crawling %s for %s", url, user_agent)
        return allowed
    except Exception as exc:
        LOG.warning("Could not read robots.txt (%s); continuing but keeping a polite delay", exc)
        return True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Crawler and reports for hematitegold.com")
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    sub = parser.add_subparsers(dest="command", required=True)

    crawl_parser = sub.add_parser("crawl", help="discover and crawl products")
    crawl_parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    crawl_parser.add_argument("--db-path", type=Path, default=None,
                              help="optional SQLite path independent from report output directory")
    crawl_parser.add_argument("--mode", choices=["http", "browser"], default="http")
    crawl_parser.add_argument("--limit", type=int, default=0, help="smoke-test limit; 0 means all discovered products")
    crawl_parser.add_argument("--concurrency", type=int, default=3)
    crawl_parser.add_argument("--delay", type=float, default=0.7, help="seconds before each product request")
    crawl_parser.add_argument("--max-load-more", type=int, default=1000)
    crawl_parser.add_argument("--top-n", type=int, default=100)
    crawl_parser.add_argument("--retries", type=int, default=4)
    crawl_parser.add_argument("--fresh", action="store_true", help="recrawl URLs already stored successfully in the target database")
    crawl_parser.add_argument("--run-id", default="", help="optional stable run identifier for a resumed external orchestration")
    crawl_parser.add_argument("--headful", action="store_true")
    crawl_parser.add_argument(
        "--browser-channel",
        default="",
        help="installed Chromium channel to use; pass an empty value to use Playwright's bundled browser",
    )
    crawl_parser.add_argument("--user-agent", default="HematiteAnalyticsBot/0.1 (+https://hematitegold.com/)")
    crawl_parser.add_argument("--skip-robots-check", action="store_true")

    report_parser = sub.add_parser("report", help="regenerate reports from the SQLite history")
    report_parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    report_parser.add_argument("--top-n", type=int, default=100)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    logging.basicConfig(level=getattr(logging, args.log_level), format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if args.command == "crawl":
        if not args.skip_robots_check and not robots_allowed(CATALOG_URL, args.user_agent):
            return 2
        asyncio.run(crawl_http(args) if args.mode == "http" else crawl(args))
    else:
        export_reports(args.output_dir, top_n=args.top_n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
