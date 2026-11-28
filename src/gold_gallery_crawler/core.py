"""Discovery, polite fetching, restartable SQLite snapshot runs."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import hashlib
import json
from pathlib import Path
import random
import re
import sqlite3
import sys
import threading
import time
from urllib.parse import urljoin, urlparse, urlunparse
from urllib.robotparser import RobotFileParser
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

from .db import connect, dumps
from .parsers import extract, number
from .sites import SITES


TZ = ZoneInfo("Asia/Tehran")
ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "gallery_databases"
USER_AGENT = "GoldBIResearchBot/1.0 (+public product research; low-rate; contact: local owner)"
_local = threading.local()


def now():
    return datetime.now(TZ).isoformat(timespec="seconds")


def session():
    if not hasattr(_local, "session"):
        s = requests.Session()
        s.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "fa-IR,fa;q=0.9,en;q=0.5"})
        _local.session = s
    return _local.session


def request(url, timeout=30, attempts=3, backoff_base=1):
    error = None
    for n in range(attempts):
        try:
            response = session().get(url, timeout=timeout, allow_redirects=True)
            if response.status_code in (429, 500, 502, 503, 504) and n + 1 < attempts:
                pause = min(60, backoff_base * (2 ** n) + random.random())
                if response.headers.get("Retry-After", "").isdigit():
                    pause = max(pause, int(response.headers["Retry-After"]))
                time.sleep(pause)
                continue
            return response
        except requests.RequestException as exc:
            error = exc
            if n + 1 < attempts:
                time.sleep(min(10, 2 ** n + random.random()))
    raise RuntimeError(str(error))


def canonical(url):
    p = urlparse(url)
    host = (p.hostname or "").lower().removeprefix("www.")
    return urlunparse((p.scheme or "https", host, p.path.rstrip("/") + "/", "", "", ""))


def robots_allowed(site, urls):
    hostnames = {urlparse(u).netloc for u in urls}
    policies = {}
    for host in hostnames:
        robots_url = f"https://{host}/robots.txt"
        try:
            response = request(robots_url, attempts=2)
            if response.status_code >= 400:
                policies[host] = None
                continue
            robot = RobotFileParser()
            robot.parse(response.text.splitlines())
            policies[host] = robot
        except Exception:
            policies[host] = None
    return {u for u in urls if policies[urlparse(u).netloc] is not None and policies[urlparse(u).netloc].can_fetch(USER_AGENT, u)}, policies


def sitemap_urls(site):
    if not site.sitemap:
        return {}, []
    pending = [site.sitemap]
    visited = set()
    found = {}
    errors = []
    while pending and len(visited) < 200:
        sitemap = pending.pop(0)
        if sitemap in visited:
            continue
        visited.add(sitemap)
        try:
            response = request(sitemap, timeout=45)
            if response.status_code >= 400:
                errors.append(f"{sitemap}: HTTP {response.status_code}")
                continue
            if "<urlset" not in response.text[:3000] and "<sitemapindex" not in response.text[:3000]:
                errors.append(f"{sitemap}: not XML sitemap")
                continue
            soup = BeautifulSoup(response.content, "xml")
            for node in soup.find_all("sitemap"):
                loc = node.find("loc")
                if loc:
                    pending.append(loc.get_text(strip=True))
            for node in soup.find_all("url"):
                loc = node.find("loc")
                if loc:
                    u = canonical(loc.get_text(strip=True))
                    if site.is_product(u):
                        found[u] = sitemap
        except Exception as exc:
            errors.append(f"{sitemap}: {exc}")
    if pending:
        errors.append("sitemap recursion cap reached")
    return found, errors


def wc_store_urls(site, max_pages=0):
    if site.key not in {"parasteh", "eli", "avanegare"}:
        return {}, {}, []
    root = f"https://{site.domain}/wp-json/wc/store/v1/products"
    urls, records, errors = {}, {}, []
    allowed, _ = robots_allowed(site, [f"{root}?per_page=100&page=1"])
    if not allowed:
        return urls, records, [f"{root}: robots.txt disallows Store API or policy unavailable"]
    # Some robots files separate rules with blank lines but still state this
    # path restriction explicitly. Respect the publisher's written intent.
    try:
        robots_text = request(f"https://{site.domain}/robots.txt", attempts=2).text
    except Exception:
        return urls, records, [f"{root}: robots.txt could not be verified"]
    if re.search(r"(?im)^Disallow:\s*/wp-json/?\s*$", robots_text):
        return urls, records, [f"{root}: robots.txt explicitly disallows /wp-json/"]
    page = 1
    seen_ids = set()
    page_cap = max_pages or 300
    while page <= page_cap:
        api_url = f"{root}?per_page=100&page={page}"
        try:
            r = request(api_url, timeout=60)
            if r.status_code >= 400:
                errors.append(f"{api_url}: HTTP {r.status_code}")
                break
            try:
                items = r.json()
            except ValueError:
                # Some WooCommerce themes print price HTML before the JSON body.
                start = r.text.find("[{")
                if start < 0:
                    raise
                items = json.loads(r.text[start:])
            if not isinstance(items, list):
                errors.append(f"{api_url}: not list")
                break
            ids = {str(x.get("id")) for x in items if isinstance(x, dict) and x.get("id") is not None}
            if items and ids and ids.issubset(seen_ids):
                errors.append(f"{api_url}: repeated product page; pagination stopped")
                break
            seen_ids.update(ids)
            for item in items:
                u = canonical(item.get("permalink", ""))
                if site.is_product(u):
                    urls[u] = api_url
                    records[u] = item
            if len(items) < 100:
                break
            page += 1
            if page % 10 == 0:
                print(f"[{site.key}] WooCommerce API pages={page - 1} products={len(urls)}", flush=True)
        except Exception as exc:
            errors.append(f"{api_url}: {exc}")
            break
    if page > page_cap and max_pages == 0:
        errors.append("WooCommerce API pagination cap reached")
    return urls, records, errors


def home_product_urls(site):
    if site.key not in {"avanegare", "ora"}:
        return {}, []
    try:
        r = request(f"https://{site.domain}/", timeout=45)
        if r.status_code >= 400:
            return {}, [f"homepage HTTP {r.status_code}"]
        soup = BeautifulSoup(r.content, "html.parser")
        found = {}
        for a in soup.find_all("a", href=True):
            u = canonical(urljoin(r.url, a["href"]))
            if site.is_product(u):
                found[u] = r.url
        return found, []
    except Exception as exc:
        return {}, [f"homepage: {exc}"]


def enrich_wc(data, item):
    if not item:
        return data
    data["site_product_id"] = data["site_product_id"] or str(item.get("id") or "") or None
    data["sku"] = data["sku"] or item.get("sku") or None
    prices = item.get("prices") or {}
    currency = prices.get("currency_code")
    divisor = 10 if currency == "IRR" else 1 if currency in {"IRT", "TOMAN"} else None
    minor = int(prices.get("currency_minor_unit") or 0)
    if divisor:
        price = number(prices.get("price"), True)
        regular = number(prices.get("regular_price"), True)
        if price and not data["price_toman"]:
            data["price_toman"] = int(price / (10 ** minor) / divisor)
            data["price_kind"] = "exact"
        if regular and price and regular > price and not data["old_price_toman"]:
            data["old_price_toman"] = int(regular / (10 ** minor) / divisor)
    if data["availability"] == "unknown" and isinstance(item.get("is_in_stock"), bool):
        data["availability"] = "in_stock" if item["is_in_stock"] else "out_of_stock"
        data["availability_raw"] = f"wc_store:is_in_stock={item['is_in_stock']}"
    rating = number(item.get("average_rating"))
    count = number(item.get("review_count"), True)
    if rating and rating > 0 and not data["rating_value"]:
        data["rating_value"] = rating
    if count is not None and data["review_count"] is None:
        data["review_count"] = count
    if not data["rating_count"] and rating and rating > 0 and count:
        data["rating_count"] = count
    categories = [x.get("name") for x in item.get("categories", []) if x.get("name")]
    if categories:
        if not data["category_raw"] or data["category_raw"] in {"محصولات", "فروشگاه", data["name"]}:
            data["category_raw"] = categories[0]
        data["category_path"] = list(dict.fromkeys(data["category_path"] + categories))
    data["images"] = list(dict.fromkeys(data["images"] + [x.get("src") for x in item.get("images", []) if x.get("src")]))[:30]
    data["raw_metrics"]["wc_store"] = item
    return data


def fetch_product(site, url, api_item):
    observed_at = now()
    try:
        if site.key == "kia":
            time.sleep(0.8)
        # Kia intermittently returns 503 on otherwise valid public pages.
        # Give that server a longer recovery interval before recording an error.
        r = request(url, timeout=35, attempts=4, backoff_base=5) if site.key == "kia" else request(url, timeout=35)
        if r.status_code >= 400:
            if site.key == "kia" and r.status_code == 503:
                # A Kia collection page has returned HTTP 503 with its full
                # rendered content. Accept a product page only when its own
                # Product JSON-LD identifies the SKU in the requested URL.
                parsed = extract(site.key, url, r.content)
                sku_in_url = urlparse(url).path.rstrip("/").split("/")[-1]
                ld_sku = (parsed or {}).get("raw_metrics", {}).get("jsonld_product", {}).get("sku")
                if parsed and ld_sku and str(ld_sku).casefold() == sku_in_url.casefold():
                    return {"url": url, "observed_at": observed_at, "http_status": 503,
                            "fetch_status": "valid_product", "error": "HTTP 503 with SKU-matched product content",
                            "sha256": hashlib.sha256(r.content).hexdigest(), "data": parsed}
            return {"url": url, "observed_at": observed_at, "http_status": r.status_code,
                    "fetch_status": "invalid_product" if r.status_code in (404, 410) else "http_error",
                    "error": r.reason}
        parsed = extract(site.key, url, r.content)
        if parsed is None:
            return {"url": url, "observed_at": observed_at, "http_status": r.status_code,
                    "fetch_status": "invalid_product", "error": "product heading/content absent"}
        parsed = enrich_wc(parsed, api_item)
        return {"url": url, "observed_at": observed_at, "http_status": r.status_code,
                "fetch_status": "valid_product", "sha256": hashlib.sha256(r.content).hexdigest(), "data": parsed}
    except Exception as exc:
        return {"url": url, "observed_at": observed_at, "http_status": None,
                "fetch_status": "fetch_error", "error": str(exc)[:500]}


def save_result(db, site, run_id, result):
    url = result["url"]
    observed = result["observed_at"]
    status = result["fetch_status"]
    product_id = None
    if status == "valid_product":
        d = result["data"]
        identifier = d["site_product_id"] or hashlib.sha256(url.encode()).hexdigest()[:24]
        product_id = f"{site.key}:{identifier}"
        db.execute(
            "INSERT INTO products(product_id,gallery_id,site_product_id,sku,name,first_seen_at,last_seen_at,latest_url,raw_category) "
            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(product_id) DO UPDATE SET "
            "site_product_id=COALESCE(excluded.site_product_id,products.site_product_id),"
            "sku=COALESCE(excluded.sku,products.sku),name=excluded.name,last_seen_at=excluded.last_seen_at,"
            "latest_url=excluded.latest_url,raw_category=COALESCE(excluded.raw_category,products.raw_category)",
            (product_id, site.key, d["site_product_id"], d["sku"], d["name"], observed, observed, url, d["category_raw"]),
        )
        db.execute(
            "INSERT INTO product_identity_history VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(gallery_id,product_id,url) DO UPDATE SET last_seen_at=excluded.last_seen_at",
            (site.key, product_id, url, d["site_product_id"], d["sku"], observed, observed,
             "site_id" if d["site_product_id"] else "url_hash"),
        )
        values = (
            run_id, product_id, observed, url, d["name"], "listed", d["availability"], d["availability_raw"],
            d["price_toman"], d["price_kind"], d["old_price_toman"], d["gold_price_toman"],
            d["weight_grams"], d["weight_kind"], d["wage_percent"], d["wage_toman"], d["karat"],
            d["material"], d["sold_count"], d["sold_count_kind"], d["stock_count"],
            d["rating_value"], d["rating_count"], d["review_count"], d["opinion_count"],
            d["favorite_count"], d["view_count"], d["category_raw"], dumps(d["category_path"]),
            dumps(d["attributes"]), dumps(d["images"]), dumps(d["branches"]),
            dumps(d["payment_options"]), dumps(d["raw_metrics"]), result["sha256"],
        )
        db.execute(
            "INSERT OR REPLACE INTO product_snapshots VALUES(" + ",".join("?" for _ in values) + ")", values
        )
        for raw_category in dict.fromkeys([d["category_raw"], *d["category_path"]]):
            if not raw_category:
                continue
            db.execute(
                "INSERT OR IGNORE INTO category_map(gallery_id,raw_category,first_seen_at) VALUES(?,?,?)",
                (site.key, raw_category, observed),
            )
        for v in d["variants"]:
            vid = f"{product_id}:{v['id']}"
            db.execute(
                "INSERT INTO product_variants VALUES(?,?,?,?,?,?) ON CONFLICT(variant_id) "
                "DO UPDATE SET last_seen_at=excluded.last_seen_at,description=excluded.description",
                (vid, product_id, v["id"], observed, observed, v["description"]),
            )
            db.execute(
                "INSERT OR REPLACE INTO variant_snapshots(run_id,variant_id,observed_at,availability,"
                "stock_count,stock_raw,weight_grams,weight_unit_raw,price_toman,wage_percent,"
                "gold_price_toman,attributes_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, vid, observed, v["availability"], v["stock_count"], v["stock_raw"],
                 v["weight_grams"], v["weight_unit_raw"], v["price_toman"], v["wage_percent"],
                 v.get("gold_price_toman"), dumps(v["attributes"])),
            )
        for review in d["reviews"]:
            db.execute(
                "INSERT OR REPLACE INTO review_observations VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, product_id, review["id"], observed, review["published_at_raw"],
                 review["rating_value"], review["text"], review["author_display"],
                 review["helpful_count"], review["unhelpful_count"], dumps(review)),
            )
        for branch in d["branches"]:
            if branch:
                db.execute(
                    "INSERT OR REPLACE INTO branch_stock_observations VALUES(?,?,?,?,?,?,?)",
                    (run_id, product_id, "", branch, observed, "in_stock", branch),
                )
    db.execute(
        "UPDATE crawl_discovery SET fetch_status=?,http_status=?,error=?,product_id=?,fetched_at=? WHERE run_id=? AND url=?",
        (status, result.get("http_status"), result.get("error"), product_id, observed, run_id, url),
    )
    db.commit()


def update_capabilities(db, run_id):
    fields = ["sold_count", "stock_count", "price_toman", "weight_grams", "rating_value", "rating_count",
              "review_count", "opinion_count", "favorite_count", "view_count", "category_raw"]
    total = db.execute("SELECT COUNT(*) FROM product_snapshots WHERE run_id=?", (run_id,)).fetchone()[0]
    for field in fields:
        count = db.execute(f"SELECT COUNT(*) FROM product_snapshots WHERE run_id=? AND {field} IS NOT NULL", (run_id,)).fetchone()[0]
        note = "crawler GET increments public viewCount by one; use raw counter with adjustment" if field == "view_count" and run_id.startswith("ora-") else "observed in successfully parsed product pages"
        db.execute("INSERT OR REPLACE INTO source_capabilities VALUES(?,?,?,?,?)",
                   (run_id, field, count, total, note))
    db.commit()


def run_site(site, limit=0, out_dir=DATA, resume=True, api_pages=0, workers=None, skip_api=False):
    db = connect(out_dir / f"{site.key}.sqlite3", site)
    previous = db.execute("SELECT run_id FROM crawl_runs WHERE gallery_id=? AND status='partial' ORDER BY started_at DESC LIMIT 1",
                          (site.key,)).fetchone() if resume else None
    run_id = previous[0] if previous else f"{site.key}-{datetime.now(TZ).strftime('%Y%m%dT%H%M%S')}-{random.randrange(10000):04d}"
    print(f"[{site.key}] run={run_id} discovery...", flush=True)
    if previous:
        # The partial run already has a durable discovery queue. Reuse it on
        # resume; a --new-run performs fresh discovery for a new period.
        discovered = {}
        wc_records = {}
        allowed = [r[0] for r in db.execute(
            "SELECT url FROM crawl_discovery WHERE run_id=? AND fetch_status!='robots_blocked'", (run_id,))]
        print(f"[{site.key}] resuming saved URL queue ({len(allowed)} allowed)", flush=True)
    else:
        sitemaps, sitemap_errors = sitemap_urls(site)
        wc_urls, wc_records, wc_errors = ({}, {}, ["skipped_by_option"]) if skip_api else wc_store_urls(site, api_pages)
        home_urls, home_errors = home_product_urls(site)
        discovered = {**sitemaps, **home_urls, **wc_urls}
        allowed, policies = robots_allowed(site, list(discovered))
        robots_blocked = len(discovered) - len(allowed)
        db.execute("INSERT INTO crawl_runs(run_id,gallery_id,started_at,status,discovery_method,discovered_urls,notes) VALUES(?,?,?,?,?,?,?)",
                   (run_id, site.key, now(), "partial", "sitemaps + WooCommerce Store API + homepage", len(discovered),
                    dumps({"sitemap_errors": sitemap_errors, "wc_errors": wc_errors, "home_errors": home_errors,
                           "robots_blocked": robots_blocked, "robots_hosts": list(policies)})))
        for url in allowed:
            db.execute("INSERT OR IGNORE INTO crawl_discovery(run_id,url,source_sitemap,fetch_status) VALUES(?,?,?,'pending')",
                       (run_id, url, discovered[url]))
        for url in set(discovered) - set(allowed):
            db.execute("INSERT OR IGNORE INTO crawl_discovery(run_id,url,source_sitemap,fetch_status,error) VALUES(?,?,?,'robots_blocked','robots.txt')",
                       (run_id, url, discovered[url]))
    db.commit()
    todo = [row[0] for row in db.execute(
        "SELECT url FROM crawl_discovery WHERE run_id=? AND fetch_status IN ('pending','fetch_error','http_error') ORDER BY url", (run_id,))]
    if limit:
        todo = todo[:limit]
    print(f"[{site.key}] discovered={len(discovered)} allowed={len(allowed)} remaining_this_call={len(todo)}", flush=True)
    completed = 0
    throttled = False
    for offset in range(0, len(todo), 30):
        batch = todo[offset:offset + 30]
        statuses = []
        with ThreadPoolExecutor(max_workers=workers or site.workers) as pool:
            futures = {pool.submit(fetch_product, site, u, wc_records.get(u)): u for u in batch}
            for future in as_completed(futures):
                result = future.result()
                save_result(db, site, run_id, result)
                statuses.append(result.get("http_status"))
                completed += 1
                if completed % 50 == 0:
                    print(f"[{site.key}] fetched={completed}/{len(todo)}", flush=True)
                time.sleep(0.12)
        if statuses.count(503) >= 5 or statuses.count(429) >= 3:
            throttled = True
            print(f"[{site.key}] circuit breaker: rate/server errors in recent batch; stop and resume later", flush=True)
            break
    update_capabilities(db, run_id)
    stats = dict(db.execute("SELECT fetch_status,COUNT(*) FROM crawl_discovery WHERE run_id=? GROUP BY fetch_status", (run_id,)))
    remaining = sum(stats.get(x, 0) for x in ("pending", "fetch_error", "http_error"))
    status = "blocked" if not allowed else "complete" if remaining == 0 else "partial"
    if throttled:
        db.execute("UPDATE crawl_runs SET notes=json_set(COALESCE(notes,'{}'),'$.throttled',1) WHERE run_id=?", (run_id,))
    db.execute("UPDATE crawl_runs SET finished_at=?,status=?,attempted_urls=?,valid_products=?,failed_urls=? WHERE run_id=?",
               (now(), status, sum(v for k, v in stats.items() if k != "pending"), stats.get("valid_product", 0),
                stats.get("fetch_error", 0) + stats.get("http_error", 0), run_id))
    db.commit()
    print(f"[{site.key}] status={status} stats={stats} db={out_dir / (site.key + '.sqlite3')}", flush=True)
    db.close()
    return status, stats


def main(argv=None):
    p = argparse.ArgumentParser(description="Collect public gold-gallery product snapshots into one SQLite DB per site")
    p.add_argument("site", choices=["all", *SITES])
    p.add_argument("--limit", type=int, default=0, help="maximum product URLs to fetch per gallery in this invocation (0=all)")
    p.add_argument("--out-dir", type=Path, default=DATA)
    p.add_argument("--new-run", action="store_true", help="start a new historical snapshot even if a partial run exists")
    p.add_argument("--api-pages", type=int, default=0, help="WooCommerce Store API pages per gallery (0=all, default=all)")
    p.add_argument("--workers", type=int, default=0, help="override concurrent product requests (0=site default)")
    p.add_argument("--skip-api", action="store_true", help="discover from sitemaps/home only; skip WooCommerce Store API")
    args = p.parse_args(argv)
    if args.limit < 0:
        p.error("--limit must be >= 0")
    if args.api_pages < 0:
        p.error("--api-pages must be >= 0")
    if args.workers < 0:
        p.error("--workers must be >= 0")
    targets = SITES.values() if args.site == "all" else [SITES[args.site]]
    for site in targets:
        run_site(site, args.limit, args.out_dir, resume=not args.new_run, api_pages=args.api_pages,
                 workers=args.workers or None, skip_api=args.skip_api)


if __name__ == "__main__":
    main()
