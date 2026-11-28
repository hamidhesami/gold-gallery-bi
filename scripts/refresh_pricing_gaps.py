"""Fetch a fresh, immutable supplement for current in-stock pricing gaps."""

from __future__ import annotations

import argparse
import csv
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
import random

from gold_gallery_crawler.core import DATA, TZ, fetch_product, now, save_result, update_capabilities
from gold_gallery_crawler.db import connect, dumps
from gold_gallery_crawler.sites import SITES


ROOT = Path(__file__).resolve().parent
PRODUCTS = ROOT / "outputs" / "gallery_bi_v2" / "product_classification.csv"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("site", choices=SITES)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--run-id", default="", help="resume an existing partial supplement")
    args = parser.parse_args()
    site = SITES[args.site]
    with PRODUCTS.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    urls = list(dict.fromkeys(r["url"] for r in rows
        if r["site"] == args.site and r["availability"] == "in_stock"
        and r["pricing_valid"] != "True" and r["product_type"] not in {"unknown", "non_jewelry"}
        and r["material_scope"] != "mixed_or_non_gold"))
    if not urls:
        print(args.site, "no current in-stock pricing gaps")
        return
    db = connect(DATA / f"{args.site}.sqlite3", site)
    if args.run_id:
        run_id = args.run_id
        exists = db.execute("SELECT 1 FROM crawl_runs WHERE run_id=? AND gallery_id=?", (run_id, site.key)).fetchone()
        if not exists:
            raise SystemExit(f"unknown run_id for {site.key}: {run_id}")
        urls = [r[0] for r in db.execute("""SELECT url FROM crawl_discovery
            WHERE run_id=? AND fetch_status IN ('pending','fetch_error','http_error') ORDER BY url""", (run_id,))]
    else:
        run_id = f"{args.site}-supplement-{datetime.now(TZ).strftime('%Y%m%dT%H%M%S')}-{random.randrange(10000):04d}"
        db.execute("INSERT INTO crawl_runs(run_id,gallery_id,started_at,status,discovery_method,discovered_urls,notes) VALUES(?,?,?,?,?,?,?)",
                   (run_id, site.key, now(), "partial", "targeted fresh pricing-gap supplement", len(urls),
                    dumps({"selection_report": str(PRODUCTS), "selection": "in_stock and pricing_valid=false"})))
        db.executemany("INSERT INTO crawl_discovery(run_id,url,source_sitemap,fetch_status) VALUES(?,?,?,'pending')",
                       [(run_id, url, "pricing_gap_report") for url in urls])
    db.commit()
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = [pool.submit(fetch_product, site, url, None) for url in urls]
        for future in as_completed(futures):
            save_result(db, site, run_id, future.result())
    update_capabilities(db, run_id)
    stats = dict(db.execute("SELECT fetch_status,COUNT(*) FROM crawl_discovery WHERE run_id=? GROUP BY fetch_status", (run_id,)))
    remaining = sum(stats.get(x, 0) for x in ("pending", "fetch_error", "http_error"))
    db.execute("UPDATE crawl_runs SET finished_at=?,status=?,attempted_urls=?,valid_products=?,failed_urls=? WHERE run_id=?",
               (now(), "complete" if remaining == 0 else "partial", sum(stats.values()) - stats.get("pending", 0),
                stats.get("valid_product", 0), stats.get("fetch_error", 0) + stats.get("http_error", 0), run_id))
    db.commit()
    db.close()
    print(args.site, run_id, stats)


if __name__ == "__main__":
    main()
