"""Enrich a completed crawl run with public review text/votes without replacing product snapshots."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import sqlite3
from pathlib import Path

from bs4 import BeautifulSoup

from gold_gallery_crawler.core import now, request
from gold_gallery_crawler.db import dumps
from gold_gallery_crawler.parsers import parsed_reviews
from gold_gallery_crawler.sites import SITES


def fetch(site, url):
    response = request(url, timeout=35)
    if response.status_code >= 400:
        return url, [], f"HTTP {response.status_code}"
    reviews = parsed_reviews(BeautifulSoup(response.content, "html.parser"), site)
    return url, reviews, None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("site", choices=list(SITES))
    p.add_argument("--db-dir", type=Path, default=Path(__file__).resolve().parents[1] / "gallery_databases")
    p.add_argument("--limit", type=int, default=0)
    args = p.parse_args()
    db = sqlite3.connect(args.db_dir / f"{args.site}.sqlite3", timeout=60)
    run = db.execute("SELECT run_id FROM crawl_runs WHERE gallery_id=? ORDER BY started_at DESC LIMIT 1", (args.site,)).fetchone()[0]
    rows = db.execute("""SELECT p.product_id,p.url FROM product_snapshots p
      WHERE p.run_id=? AND p.review_count>0 AND NOT EXISTS
      (SELECT 1 FROM review_observations r WHERE r.run_id=p.run_id AND r.product_id=p.product_id)
      ORDER BY p.url""", (run,)).fetchall()
    if args.limit:
        rows = rows[:args.limit]
    lookup = {url: pid for pid, url in rows}
    count = 0
    failures = []
    with ThreadPoolExecutor(max_workers=SITES[args.site].workers) as pool:
        futures = [pool.submit(fetch, args.site, url) for _, url in rows]
        for future in as_completed(futures):
            url, reviews, error = future.result()
            if error:
                failures.append((url, error))
                continue
            observed = now()
            for review in reviews:
                db.execute("INSERT OR REPLACE INTO review_observations VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                           (run, lookup[url], review["id"], observed, review["published_at_raw"],
                            review["rating_value"], review["text"], review["author_display"],
                            review["helpful_count"], review["unhelpful_count"], dumps(review)))
                count += 1
            db.commit()
    print(f"site={args.site} run={run} pages={len(rows)} reviews_saved={count} failures={len(failures)}")
    for url, error in failures[:10]:
        print(url, error)


if __name__ == "__main__":
    main()
