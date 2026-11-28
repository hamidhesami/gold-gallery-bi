"""Create a full catalog snapshot from public WooCommerce Store API records."""

import argparse
from datetime import datetime
import hashlib
from pathlib import Path
import random
import re

from gold_gallery_crawler.core import DATA, TZ, enrich_wc, now, robots_allowed, wc_store_urls, save_result, update_capabilities
from gold_gallery_crawler.db import connect, dumps
from gold_gallery_crawler.parsers import number
from gold_gallery_crawler.sites import SITES


def data_from_api(item):
    weight = number(item.get("weight"))
    data = {
        "name": item.get("name") or "", "site_product_id": str(item.get("id")) if item.get("id") is not None else None,
        "sku": item.get("sku"), "availability": "unknown", "availability_raw": None,
        "price_toman": None, "price_kind": None, "old_price_toman": None, "gold_price_toman": None,
        "weight_grams": weight, "weight_kind": "selected" if weight else "missing",
        "wage_percent": None, "wage_toman": None, "karat": None, "material": None,
        "sold_count": None, "sold_count_kind": "missing", "stock_count": None,
        "rating_value": None, "rating_count": None, "review_count": None, "opinion_count": None,
        "favorite_count": None, "view_count": None, "category_raw": None,
        "category_path": [], "attributes": {}, "images": [], "branches": [], "payment_options": [],
        "raw_metrics": {"source_kind": "wc_store_api"}, "variants": [], "reviews": [],
    }
    data = enrich_wc(data, item)
    labels = [str(x.get("name") or "") for x in (item.get("tags") or []) + (item.get("categories") or []) if isinstance(x, dict)]
    for label in labels:
        match = re.search(r"([\d۰-۹.,٫]+)\s*(?:٪|%)\s*اجرت", label)
        if match:
            data["wage_percent"] = number(match.group(1))
            data["attributes"]["declared_wage_source"] = "wc_store_tag_or_category"
            break
    return data


def main():
    p = argparse.ArgumentParser()
    p.add_argument("site", choices=["parasteh", "eli", "avanegare"])
    p.add_argument("--out-dir", type=Path, default=DATA)
    args = p.parse_args()
    site = SITES[args.site]
    urls, records, errors = wc_store_urls(site, max_pages=0)
    allowed, _ = robots_allowed(site, list(urls))
    run_id = f"{site.key}-api-{datetime.now(TZ).strftime('%Y%m%dT%H%M%S')}-{random.randrange(10000):04d}"
    db = connect(args.out_dir / f"{site.key}.sqlite3", site)
    db.execute("INSERT INTO crawl_runs(run_id,gallery_id,started_at,status,discovery_method,discovered_urls,notes) VALUES(?,?,?,?,?,?,?)",
               (run_id, site.key, now(), "partial", "public WooCommerce Store API", len(urls),
                dumps({"api_errors": errors, "robots_blocked": len(urls) - len(allowed)})))
    for url in urls:
        db.execute("INSERT INTO crawl_discovery(run_id,url,source_sitemap,fetch_status,error) VALUES(?,?,?,?,?)",
                   (run_id, url, "public WooCommerce Store API", "pending" if url in allowed else "robots_blocked",
                    None if url in allowed else "robots.txt"))
    db.commit()
    for index, url in enumerate(sorted(allowed), 1):
        item = records[url]
        data = data_from_api(item)
        if not data["name"]:
            db.execute("UPDATE crawl_discovery SET fetch_status='invalid_product',error='API product name empty',fetched_at=? WHERE run_id=? AND url=?",
                       (now(), run_id, url))
            db.commit()
            continue
        observed = now()
        raw = dumps(item).encode()
        save_result(db, site, run_id, {"url": url, "observed_at": observed, "http_status": 200,
                                      "fetch_status": "valid_product", "sha256": hashlib.sha256(raw).hexdigest(),
                                      "data": data})
        if index % 100 == 0:
            print(f"[{site.key}] API products saved {index}/{len(allowed)}", flush=True)
    update_capabilities(db, run_id)
    stats = dict(db.execute("SELECT fetch_status,COUNT(*) FROM crawl_discovery WHERE run_id=? GROUP BY fetch_status", (run_id,)))
    status = "complete" if not errors and stats.get("pending", 0) == 0 else "partial"
    db.execute("UPDATE crawl_runs SET status=?,finished_at=?,attempted_urls=?,valid_products=?,failed_urls=? WHERE run_id=?",
               (status, now(), len(allowed), stats.get("valid_product", 0), 0, run_id))
    db.commit()
    print(f"[{site.key}] API catalog status={status} products={stats.get('valid_product',0)} errors={len(errors)} db={args.out_dir / (site.key + '.sqlite3')}")


if __name__ == "__main__":
    main()
