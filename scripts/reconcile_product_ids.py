"""Join older URL-hash identities to later site IDs using the same canonical URL."""

import argparse
from pathlib import Path
import sqlite3


def main():
    p = argparse.ArgumentParser()
    p.add_argument("site")
    p.add_argument("--db-dir", type=Path, default=Path(__file__).resolve().parents[1] / "gallery_databases")
    args = p.parse_args()
    db = sqlite3.connect(args.db_dir / f"{args.site}.sqlite3")
    db.execute("PRAGMA foreign_keys=OFF")
    # These child lookups are otherwise full scans for each URL-hash identity.
    for table in ("product_identity_history", "crawl_discovery", "review_observations",
                  "branch_stock_observations", "product_variants"):
        db.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_product ON {table}(product_id)")
    # A public site ID wins over a URL hash when both were observed at the same URL.
    mappings = db.execute("""SELECT DISTINCT older.product_id, newer.product_id
      FROM product_snapshots older JOIN product_snapshots newer ON older.url=newer.url
      JOIN products target ON target.product_id=newer.product_id
      WHERE older.product_id<>newer.product_id AND older.product_id LIKE ?
        AND older.product_id NOT IN (SELECT product_id FROM products WHERE site_product_id IS NOT NULL)
        AND target.site_product_id IS NOT NULL""", (args.site + ":%",)).fetchall()
    if len({old for old, _ in mappings}) != len(mappings):
        raise RuntimeError("one URL-hash identity matched multiple site IDs")
    db.execute("BEGIN IMMEDIATE")
    try:
        for old, new in mappings:
            collision = db.execute("""SELECT 1 FROM product_snapshots a
              JOIN product_snapshots b ON a.run_id=b.run_id
              WHERE a.product_id=? AND b.product_id=? LIMIT 1""", (old, new)).fetchone()
            if collision:
                raise RuntimeError(f"snapshot collision for {old} -> {new}")
            db.execute("""INSERT OR IGNORE INTO product_identity_history
              (gallery_id,product_id,url,site_product_id,sku,first_seen_at,last_seen_at,confidence)
              SELECT gallery_id,?,url,site_product_id,sku,first_seen_at,last_seen_at,'url_match'
              FROM product_identity_history WHERE product_id=?""", (new, old))
            for table in ["product_snapshots", "review_observations", "branch_stock_observations", "product_variants"]:
                db.execute(f"UPDATE {table} SET product_id=? WHERE product_id=?", (new, old))
            db.execute("UPDATE crawl_discovery SET product_id=? WHERE product_id=?", (new, old))
            db.execute("DELETE FROM product_identity_history WHERE product_id=?", (old,))
            db.execute("DELETE FROM products WHERE product_id=?", (old,))
        violations = db.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError(f"foreign key violations: {violations[:10]}")
        db.commit()
    except Exception:
        db.rollback()
        raise
    print(f"site={args.site} identities_merged={len(mappings)} foreign_key_violations=0")


if __name__ == "__main__":
    main()
