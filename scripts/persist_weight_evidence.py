"""Append a reproducible weight audit to each gallery database.

The source crawler snapshots stay immutable. Re-running this command creates
another audit run, so later corrections do not erase earlier interpretations.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import sqlite3
import uuid
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRODUCTS = ROOT / "outputs/gallery_bi_v2/product_classification.csv"
DB_DIR = ROOT / "gallery_databases"


def main() -> None:
    by_site = defaultdict(list)
    with PRODUCTS.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            by_site[row["site"]].append(row)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    audit_id = f"weight-audit-{now.replace(':', '').replace('+', '')}-{uuid.uuid4().hex[:6]}"
    for site, rows in by_site.items():
        con = sqlite3.connect(DB_DIR / f"{site}.sqlite3", timeout=60)
        con.execute("PRAGMA busy_timeout=60000")
        with con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS weight_audit_runs (
                    audit_id TEXT PRIMARY KEY, created_at_utc TEXT NOT NULL,
                    source_report TEXT NOT NULL, product_count INTEGER NOT NULL,
                    method_version TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS weight_evidence (
                    audit_id TEXT NOT NULL, product_id TEXT NOT NULL,
                    source_run_id TEXT NOT NULL, source_observed_at TEXT,
                    source_url TEXT, availability TEXT, material_scope TEXT,
                    weight_g REAL, weight_raw TEXT, weight_unit_raw TEXT,
                    weight_source TEXT NOT NULL, weight_missing_reason TEXT,
                    PRIMARY KEY (audit_id, product_id),
                    FOREIGN KEY (audit_id) REFERENCES weight_audit_runs(audit_id)
                );
                CREATE INDEX IF NOT EXISTS weight_evidence_product
                    ON weight_evidence(product_id, audit_id);
            """)
            con.execute("INSERT INTO weight_audit_runs VALUES (?,?,?,?,?)",
                        (audit_id, now, str(PRODUCTS), len(rows), "weight-handoff-v1"))
            con.executemany("""INSERT INTO weight_evidence
                (audit_id, product_id, source_run_id, source_observed_at,
                 source_url, availability, material_scope, weight_g,
                 weight_raw, weight_unit_raw, weight_source, weight_missing_reason)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", [
                (audit_id, r["product_id"], r["weight_source_run_id"],
                 r["weight_source_observed_at"], r["weight_source_url"],
                 r["availability"], r["material_scope"],
                 float(r["weight_g"]) if r["weight_g"] else None,
                 r["weight_raw"], r["weight_unit_raw"],
                 r["weight_source"], r["weight_missing_reason"])
                for r in rows
            ])
        reasons = Counter(r["weight_missing_reason"] for r in rows if r["weight_missing_reason"])
        print(site, len(rows), "known", sum(bool(r["weight_g"]) for r in rows), "missing", dict(reasons))
        con.close()
    # Retain anomalous option values verbatim. They must never be silently
    # converted by moving a decimal point or assigned to another product.
    con = sqlite3.connect(DB_DIR / "eli.sqlite3")
    con.execute("""CREATE TABLE IF NOT EXISTS weight_unit_anomalies (
        audit_id TEXT NOT NULL, product_id TEXT NOT NULL, source_run_id TEXT NOT NULL,
        weight_raw REAL NOT NULL, unit_raw TEXT, variant_attributes_json TEXT,
        decision TEXT NOT NULL,
        PRIMARY KEY (audit_id,product_id,source_run_id,weight_raw)
    )""")
    anomalies = con.execute("""SELECT DISTINCT v.product_id, s.run_id,
        s.weight_grams, s.weight_unit_raw, s.attributes_json
        FROM variant_snapshots s JOIN product_variants v ON v.variant_id=s.variant_id
        WHERE s.weight_grams>50 ORDER BY v.product_id,s.weight_grams""").fetchall()
    anomaly_path = PRODUCTS.parent / "weight_unit_anomalies.csv"
    with anomaly_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["site", "product_id", "source_run_id", "weight_raw", "unit_raw", "variant_attributes_json", "decision"])
        writer.writerows(("eli", *r, "excluded_pending_unit_review") for r in anomalies)
    with con:
        con.executemany("INSERT OR IGNORE INTO weight_unit_anomalies VALUES (?,?,?,?,?,?,?)",
                        [(audit_id, *r, "excluded_pending_unit_review") for r in anomalies])
    con.close()
    print("unit_anomalies", len(anomalies), anomaly_path)
    print("audit_id", audit_id)


if __name__ == "__main__":
    main()
