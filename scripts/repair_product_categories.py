"""Remove product titles mistakenly classified as breadcrumb categories."""

import argparse
import json
from pathlib import Path
import sqlite3

from gold_gallery_crawler.sites import SITES


GENERIC = {"خانه", "صفحه اصلی", "فروشگاه", "محصولات"}


def repair(site, db_dir):
    db = sqlite3.connect(db_dir / f"{site}.sqlite3", timeout=60)
    rows = db.execute("""SELECT run_id,product_id,name,category_raw,category_path_json,
      raw_metrics_json,observed_at FROM product_snapshots""").fetchall()
    changed = 0
    db.execute("BEGIN IMMEDIATE")
    try:
        for run_id, product_id, name, category, path_json, raw_json, observed in rows:
            if site == "ora":
                continue  # Aura's category comes from its product object.
            original_category = category
            path = json.loads(path_json or "[]")
            clean = [x for x in path if str(x).strip().casefold() != name.strip().casefold()]
            if category and category.strip().casefold() == name.strip().casefold():
                category = None
            if category in GENERIC or not category:
                raw = json.loads(raw_json or "{}")
                wc_categories = [x.get("name") for x in (raw.get("wc_store") or {}).get("categories", [])
                                 if x.get("name") and x.get("name") not in GENERIC]
                category = (wc_categories[0] if wc_categories else
                            next((x for x in reversed(clean) if x not in GENERIC), None))
            if clean != path or category != original_category:
                db.execute("""UPDATE product_snapshots SET category_raw=?,category_path_json=?
                  WHERE run_id=? AND product_id=?""",
                           (category, json.dumps(clean, ensure_ascii=False, separators=(",", ":")), run_id, product_id))
                changed += 1
        db.execute("DELETE FROM category_map WHERE gallery_id=? AND normalized_category IS NULL", (site,))
        for category, path_json, observed in db.execute(
                "SELECT category_raw,category_path_json,observed_at FROM product_snapshots"):
            for raw_category in dict.fromkeys([category, *json.loads(path_json or "[]")]):
                if raw_category and raw_category not in GENERIC:
                    db.execute("""INSERT OR IGNORE INTO category_map
                      (gallery_id,raw_category,first_seen_at) VALUES(?,?,?)""",
                               (site, raw_category, observed))
        db.execute("""UPDATE products SET raw_category=(
          SELECT s.category_raw FROM product_snapshots s
          WHERE s.product_id=products.product_id AND s.category_raw IS NOT NULL
          ORDER BY s.observed_at DESC LIMIT 1)
          WHERE gallery_id=?""", (site,))
        for run_id, total, covered in db.execute("""SELECT run_id,count(*),
          sum(category_raw IS NOT NULL) FROM product_snapshots GROUP BY run_id"""):
            db.execute("""INSERT INTO source_capabilities
              (run_id,field,observed_products,eligible_products,notes)
              VALUES(?,'category_raw',?,?,?)
              ON CONFLICT(run_id,field) DO UPDATE SET
              observed_products=excluded.observed_products,eligible_products=excluded.eligible_products""",
                       (run_id, covered, total, "product title removed from breadcrumb categories"))
        db.commit()
    except Exception:
        db.rollback()
        raise
    print(site, "snapshots_repaired", changed, "raw_categories",
          db.execute("SELECT count(*) FROM category_map WHERE gallery_id=?", (site,)).fetchone()[0])


def main():
    p = argparse.ArgumentParser()
    p.add_argument("sites", nargs="+", choices=list(SITES))
    p.add_argument("--db-dir", type=Path, default=Path(__file__).resolve().parents[1] / "gallery_databases")
    args = p.parse_args()
    for site in args.sites:
        repair(site, args.db_dir)


if __name__ == "__main__":
    main()
