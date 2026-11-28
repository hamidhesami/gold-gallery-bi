"""Recover published minimum variant prices from saved Avanegare JSON-LD."""

import argparse
import json
from pathlib import Path
import sqlite3


DEFAULT_DB = Path(__file__).resolve().parents[1] / "gallery_databases" / "avanegare.sqlite3"


def repair(path: Path) -> dict[str, int]:
    db = sqlite3.connect(path)
    counts: dict[str, int] = {}
    with db:
        rows = db.execute(
            "SELECT run_id,product_id,raw_metrics_json FROM product_snapshots "
            "WHERE price_toman IS NULL"
        ).fetchall()
        for run_id, product_id, raw in rows:
            try:
                product = json.loads(raw or "{}").get("jsonld_product") or {}
                offers = product.get("offers") or []
                if isinstance(offers, dict):
                    offers = [offers]
                offer = next((x for x in offers if isinstance(x, dict) and
                              x.get("@type") == "AggregateOffer" and x.get("lowPrice")), None)
                if not offer:
                    continue
                currency = offer.get("priceCurrency")
                if currency not in {"IRR", "IRT", "TOMAN"}:
                    continue
                low = int(float(offer["lowPrice"]))
                high = int(float(offer.get("highPrice") or low))
                if low <= 0 or high < low or (currency == "IRR" and low % 10):
                    continue
                price = low // 10 if currency == "IRR" else low
            except (ValueError, TypeError, AttributeError, json.JSONDecodeError):
                continue
            db.execute(
                "UPDATE product_snapshots SET price_toman=?,price_kind='minimum_variant' "
                "WHERE run_id=? AND product_id=? AND price_toman IS NULL",
                (price, run_id, product_id),
            )
            counts[run_id] = counts.get(run_id, 0) + 1
        for run_id, count in counts.items():
            db.execute(
                "UPDATE crawl_runs SET notes=json_set(COALESCE(notes,'{}'),"
                "'$.price_backfill_from_saved_jsonld',?) WHERE run_id=?",
                (count, run_id),
            )
            db.execute(
                "INSERT OR REPLACE INTO source_capabilities(run_id,field,observed_products,eligible_products,notes) "
                "SELECT ?, 'price_toman', COUNT(price_toman), COUNT(*), "
                "'minimum variant price from saved AggregateOffer JSON-LD when applicable' "
                "FROM product_snapshots WHERE run_id=?", (run_id, run_id),
            )
    db.close()
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args()
    print(repair(args.db))
