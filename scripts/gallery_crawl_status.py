"""Print current run and field coverage from gallery SQLite databases."""

import argparse
import json
from pathlib import Path
import sqlite3

from gold_gallery_crawler.sites import SITES


FIELDS = ["price_toman", "weight_grams", "sold_count", "stock_count", "rating_value",
          "rating_count", "review_count", "opinion_count", "favorite_count", "view_count", "category_raw"]


def status(db_dir, all_runs=False):
    report = []
    for site in SITES.values():
        path = db_dir / f"{site.key}.sqlite3"
        if not path.exists():
            report.append({"site": site.key, "name": site.name, "database": str(path), "status": "missing"})
            continue
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        runs = db.execute("SELECT * FROM crawl_runs ORDER BY started_at DESC" + ("" if all_runs else " LIMIT 1")).fetchall()
        if not runs:
            report.append({"site": site.key, "name": site.name, "database": str(path), "status": "empty"})
            continue
        for record in runs:
            run = dict(record)
            stats = dict(db.execute("SELECT fetch_status,COUNT(*) FROM crawl_discovery WHERE run_id=? GROUP BY fetch_status",
                                    (run["run_id"],)))
            coverage = {field: db.execute(f"SELECT COUNT(*) FROM product_snapshots WHERE run_id=? AND {field} IS NOT NULL",
                                          (run["run_id"],)).fetchone()[0] for field in FIELDS}
            coverage["variants"] = db.execute("SELECT COUNT(*) FROM variant_snapshots WHERE run_id=?", (run["run_id"],)).fetchone()[0]
            coverage["reviews_text"] = db.execute("SELECT COUNT(*) FROM review_observations WHERE run_id=?", (run["run_id"],)).fetchone()[0]
            coverage["raw_categories"] = db.execute("SELECT COUNT(*) FROM category_map").fetchone()[0]
            report.append({"site": site.key, "name": site.name, "database": str(path), "run_id": run["run_id"],
                           "status": run["status"], "started_at": run["started_at"], "finished_at": run["finished_at"],
                           "discovered_urls": run["discovered_urls"], "fetch_status": stats, "coverage": coverage,
                           "notes": json.loads(run["notes"]) if run["notes"] else {}})
        db.close()
    # Hematite comes from a separate crawler with a different, single-table schema.
    # Keep its counts separate from the normalized gallery run model.
    path = db_dir / "hematite.sqlite3"
    if path.exists():
        db = sqlite3.connect(path)
        count = db.execute("SELECT COUNT(*) FROM product_snapshots").fetchone()[0]
        coverage = {}
        for target, source in {"price_toman": "price_toman", "weight_grams": "selected_weight_g",
                               "sold_count": "sold_count", "stock_count": "stock_count",
                               "rating_value": "rating", "review_count": "review_count",
                               "category_raw": "category"}.items():
            coverage[target] = db.execute(f"SELECT COUNT(*) FROM product_snapshots WHERE {source} IS NOT NULL").fetchone()[0]
        for target, source in {"sold_count_positive": "sold_count", "stock_count_positive": "stock_count",
                               "rating_value_positive": "rating", "review_count_positive": "review_count"}.items():
            coverage[target] = db.execute(f"SELECT COUNT(*) FROM product_snapshots WHERE {source}>0").fetchone()[0]
        coverage["weight_options_nonempty"] = db.execute(
            "SELECT COUNT(*) FROM product_snapshots WHERE weight_options_json IS NOT NULL "
            "AND weight_options_json NOT IN ('[]','null','')"
        ).fetchone()[0]
        first, last = db.execute("SELECT MIN(fetched_at),MAX(fetched_at) FROM product_snapshots").fetchone()
        report.append({"site": "hematite", "name": "هماتیت", "database": str(path),
                       "schema": "legacy_hematite_product_snapshots", "run_id": "",
                       "status": "imported_snapshot", "started_at": first, "finished_at": last,
                       "discovered_urls": count, "fetch_status": {"valid_product": count},
                       "coverage": coverage,
                       "notes": {"source_database": "external legacy Hematite snapshot; see docs/history/GALLERY_DATA_HANDOFF_FA.md",
                                 "distinct_urls": db.execute("SELECT COUNT(DISTINCT url) FROM product_snapshots").fetchone()[0],
                                 "schema_is_different": True}})
        db.close()
    else:
        report.append({"site": "hematite", "name": "هماتیت", "database": str(path), "status": "missing"})
    return report


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--db-dir", type=Path, default=Path(__file__).resolve().parents[1] / "gallery_databases")
    p.add_argument("--json", action="store_true")
    p.add_argument("--all-runs", action="store_true", help="show historical and in-progress runs too")
    args = p.parse_args()
    rows = status(args.db_dir, args.all_runs)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        print("site\trun_id\tstatus\tdiscovered\tvalid\tinvalid\terrors\tprice\tweight\tsold\tviews\treviews\tvariants")
        for r in rows:
            f = r.get("fetch_status", {})
            c = r.get("coverage", {})
            print("\t".join(str(x) for x in [r["site"], r.get("run_id", ""), r["status"], r.get("discovered_urls", 0),
                f.get("valid_product", 0), f.get("invalid_product", 0), f.get("fetch_error", 0) + f.get("http_error", 0),
                c.get("price_toman", 0), c.get("weight_grams", 0), c.get("sold_count", 0), c.get("view_count", 0),
                c.get("review_count", 0), c.get("variants", 0)]))


if __name__ == "__main__":
    main()
