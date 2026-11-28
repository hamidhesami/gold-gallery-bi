"""Append an auditable pricing interpretation without rewriting crawl snapshots."""

from __future__ import annotations

import csv
import datetime as dt
import json
import hashlib
import re
import sqlite3
import uuid
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRODUCTS = ROOT / "outputs/gallery_bi_v2/product_classification.csv"
DB_DIR = ROOT / "gallery_databases"
FA_NUM = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫", "01234567890123456789.")


def val(row: dict, key: str):
    value = row.get(key, "")
    return None if value in (None, "") else value


def num(row: dict, key: str):
    value = val(row, key)
    return float(value) if value is not None else None


def parse_num(value: str):
    cleaned = re.sub(r"[^0-9.]", "", value.translate(FA_NUM).replace("٬", "").replace(",", ""))
    return float(cleaned) if cleaned else None


def eli_rows(text: str):
    marker = "خرید وزن اجرت ویژگی متعلقات قیمت موجود در شعبه"
    if marker not in text:
        return []
    segment = text.split(marker, 1)[1].split("کد :", 1)[0]
    pattern = re.compile(r"([\d۰-۹]+(?:[.٫][\d۰-۹]+)?)\s+([\d۰-۹]+(?:[.٫][\d۰-۹]+)?)\s*%"
                         r"(.{0,130}?)(?=(?:[\d۰-۹]+(?:[.٫][\d۰-۹]+)?)\s+[\d۰-۹]+(?:[.٫][\d۰-۹]+)?\s*%|$)")
    out = []
    for pos, match in enumerate(pattern.finditer(segment)):
        weight, wage = parse_num(match.group(1)), parse_num(match.group(2))
        prices = [parse_num(x) for x in re.findall(r"[\d۰-۹][\d۰-۹,٬]*\s*تومان", match.group(3))]
        prices = [x for x in prices if x and x > 0]
        if weight and weight <= 50 and prices:
            out.append((pos, weight, wage, prices[-1], match.group(0)))
    return out


def main() -> None:
    by_site = defaultdict(list)
    with PRODUCTS.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            by_site[row["site"]].append(row)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    audit_id = f"pricing-audit-{now.replace(':', '').replace('+', '')}-{uuid.uuid4().hex[:6]}"
    for site, rows in by_site.items():
        con = sqlite3.connect(DB_DIR / f"{site}.sqlite3", timeout=60)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=60000")
        with con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS pricing_audit_runs (
                    audit_id TEXT PRIMARY KEY, created_at_utc TEXT NOT NULL,
                    source_report TEXT NOT NULL, product_count INTEGER NOT NULL,
                    method_version TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pricing_evidence (
                    audit_id TEXT NOT NULL, product_id TEXT NOT NULL, variant_id TEXT NOT NULL DEFAULT '',
                    source_run_id TEXT NOT NULL, observed_at TEXT, source_url TEXT,
                    availability TEXT, availability_raw TEXT,
                    final_price_toman REAL, price_kind TEXT, price_source TEXT,
                    weight_g REAL, weight_kind TEXT, weight_source TEXT,
                    site_gold_price_toman_per_g REAL, gold_price_source TEXT,
                    declared_wage_percent REAL, declared_wage_observed INTEGER NOT NULL,
                    declared_wage_source TEXT, component_cost_toman REAL, component_details_json TEXT,
                    effective_premium_percent REAL, pricing_valid INTEGER NOT NULL,
                    pricing_exclusion_reason TEXT, raw_source_sha256 TEXT,
                    PRIMARY KEY (audit_id, product_id, variant_id),
                    FOREIGN KEY (audit_id) REFERENCES pricing_audit_runs(audit_id)
                );
                CREATE INDEX IF NOT EXISTS pricing_evidence_product
                    ON pricing_evidence(product_id, audit_id);
                CREATE TABLE IF NOT EXISTS pricing_variant_evidence (
                    audit_id TEXT NOT NULL, product_id TEXT NOT NULL, variant_id TEXT NOT NULL,
                    source_run_id TEXT NOT NULL, observed_at TEXT, source_url TEXT,
                    availability TEXT, availability_raw TEXT,
                    final_price_toman REAL, price_kind TEXT, price_source TEXT,
                    weight_g REAL, weight_kind TEXT, weight_source TEXT, weight_unit_raw TEXT,
                    site_gold_price_toman_per_g REAL, gold_price_source TEXT,
                    declared_wage_percent REAL, declared_wage_observed INTEGER NOT NULL,
                    declared_wage_source TEXT, component_cost_toman REAL, component_details_json TEXT,
                    effective_premium_percent REAL, pricing_valid INTEGER NOT NULL,
                    pricing_exclusion_reason TEXT, raw_source_sha256 TEXT,
                    PRIMARY KEY (audit_id, product_id, variant_id)
                );
            """)
            con.execute("INSERT INTO pricing_audit_runs VALUES (?,?,?,?,?)",
                        (audit_id, now, str(PRODUCTS), len(rows), "pricing-handoff-v1"))
            con.executemany("""INSERT INTO pricing_evidence VALUES
                (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", [
                (audit_id, r["product_id"], "", r["run_id"], val(r, "observed_at"), r["url"],
                 val(r, "availability"), val(r, "availability_raw"), num(r, "final_price_toman"),
                 val(r, "price_kind"), val(r, "price_source"), num(r, "weight_g"),
                 val(r, "weight_kind"), val(r, "weight_source"), num(r, "gold_price_toman"),
                 val(r, "gold_price_source"), num(r, "declared_wage_percent"),
                 int(r.get("declared_wage_observed", "False").lower() == "true"),
                 val(r, "declared_wage_source"), num(r, "component_cost_toman"),
                 val(r, "component_details_json"), num(r, "effective_premium_percent"),
                 int(r.get("pricing_valid", "False").lower() == "true"),
                 val(r, "effective_premium_exclusion_reason"), val(r, "raw_source_sha256"))
                for r in rows
            ])
            # Preserve row-level variant evidence.  Product CSV values provide
            # the same-page site rate; price and weight remain variant-local.
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if site == "hematite" and "hematite_variant_snapshots" in tables:
                source_run = rows[0]["run_id"]
                product_map = {r["product_id"]: r for r in rows}
                variant_records = []
                for v in con.execute("SELECT * FROM hematite_variant_snapshots WHERE run_id=?", (source_run,)):
                    p = product_map.get(v["product_id"])
                    if not p:
                        continue
                    price = float(v["final_price_toman"] or 0) or None
                    weight = float(v["weight_g"] or 0) or None
                    gold = float(v["site_gold_price_toman_per_g"] or 0) or None
                    wage = float(v["declared_wage_percent"]) if v["declared_wage_percent"] is not None else None
                    reason = v["pricing_exclusion_reason"] or ""
                    if not reason and not price:
                        reason = "variant_final_price_not_observed"
                    elif not reason and not weight:
                        reason = "variant_weight_not_observed"
                    elif not reason and not gold:
                        reason = "same_observation_site_gold_rate_not_observed"
                    valid = bool(v["pricing_valid"]) and not reason
                    premium = 100 * (price / (weight * gold) - 1) if valid else None
                    raw = v["attributes_json"] or ""
                    variant_records.append((audit_id, v["product_id"], v["variant_id"], source_run,
                        v["observed_at"], v["url"], p["availability"], p["availability_raw"], price,
                        "formula_aligned", "hematite_site_formula", weight, "variant", "weight_option",
                        v["weight_unit_raw"], gold, "same_page_site_rate", wage, int(wage is not None),
                        "same_product_formula", v["component_cost_toman"], raw if v["component_cost_toman"] else None,
                        premium, int(valid), reason or None,
                        hashlib.sha256(raw.encode()).hexdigest() if raw else None))
                con.executemany("INSERT INTO pricing_variant_evidence VALUES (" + ",".join("?" * 26) + ")",
                                variant_records)
                print(site, "variants", len(variant_records), "variant_valid", sum(x[23] for x in variant_records))
            if "variant_snapshots" in tables and con.execute("SELECT COUNT(*) FROM variant_snapshots").fetchone()[0]:
                if site == "eli":
                    source_run = con.execute("""SELECT run_id FROM crawl_runs
                        WHERE status='complete' AND run_id NOT LIKE '%-api-%'
                        ORDER BY started_at DESC LIMIT 1""").fetchone()[0]
                elif site in {"kia", "parasteh"}:
                    supplement = con.execute("""SELECT run_id FROM crawl_runs
                        WHERE status='complete' AND run_id LIKE ?
                        ORDER BY started_at DESC LIMIT 1""", (f"{site}-supplement-%",)).fetchone()
                    source_run = supplement[0] if supplement else rows[0]["run_id"]
                else:
                    source_run = rows[0]["run_id"]
                variant_columns = {r[1] for r in con.execute("PRAGMA table_info(variant_snapshots)")}
                gold_expr = "s.gold_price_toman" if "gold_price_toman" in variant_columns else "NULL"
                product_map = {r["product_id"]: r for r in rows}
                product_by_url = {r["url"]: r for r in rows}
                source_urls = dict(con.execute(
                    "SELECT product_id,url FROM product_snapshots WHERE run_id=?", (source_run,)))
                variant_records = []
                for v in con.execute(f"""SELECT v.product_id,v.variant_id,s.run_id,s.observed_at,
                        s.availability,s.stock_raw,s.weight_grams,s.weight_unit_raw,s.price_toman,
                        s.wage_percent,{gold_expr} AS variant_gold,s.attributes_json
                        FROM variant_snapshots s JOIN product_variants v ON v.variant_id=s.variant_id
                        WHERE s.run_id=?""", (source_run,)):
                    p = product_map.get(v["product_id"]) or product_by_url.get(source_urls.get(v["product_id"], ""))
                    if not p:
                        continue
                    gold = float(v["variant_gold"] or num(p, "gold_price_toman") or 0) or None
                    weight = float(v["weight_grams"] or 0) or None
                    price = float(v["price_toman"] or 0) or None
                    wage = float(v["wage_percent"]) if v["wage_percent"] is not None else None
                    reason = ""
                    if site == "eli" and weight and weight > 50:
                        reason = "weight_over_50_pending_unit_review"
                    elif not price:
                        reason = "variant_final_price_not_observed"
                    elif not weight:
                        reason = "variant_weight_not_observed"
                    elif not gold:
                        reason = "same_observation_site_gold_rate_not_observed"
                    valid = not reason
                    premium = 100 * (price / (weight * gold) - 1) if valid else None
                    raw = v["attributes_json"] or ""
                    try:
                        attrs = json.loads(raw or "{}")
                    except (TypeError, ValueError):
                        attrs = {}
                    component = attrs.get("extra_price") or attrs.get("accessories")
                    if component is None and isinstance(attrs.get("priceDetail"), dict):
                        component = attrs["priceDetail"].get("additive")
                    try:
                        component = float(component) if component is not None else None
                    except (TypeError, ValueError):
                        component = None
                    variant_records.append((audit_id, p["product_id"], v["variant_id"], v["run_id"],
                        v["observed_at"], p["url"], v["availability"], v["stock_raw"], price,
                        "exact" if price else None, "variant_snapshot" if price else None, weight,
                        "variant" if weight else None, "variant_snapshot" if weight else None,
                        v["weight_unit_raw"], gold, "same_page_product_rate" if gold else None,
                        wage, int(wage is not None), "same_variant_row" if wage is not None else None,
                        component, json.dumps(attrs, ensure_ascii=False, separators=(",", ":")) if component is not None else None,
                        premium, int(valid), reason or None,
                        hashlib.sha256(raw.encode()).hexdigest() if raw else None))
                con.executemany("INSERT INTO pricing_variant_evidence VALUES (" + ",".join("?" * 26) + ")",
                                variant_records)
                if site == "eli":
                    synthetic = []
                    for source in con.execute("SELECT product_id,observed_at,raw_metrics_json FROM product_snapshots WHERE run_id=?", (source_run,)):
                        p = product_map.get(source["product_id"])
                        if not p:
                            continue
                        try:
                            text = json.loads(source["raw_metrics_json"] or "{}").get("text_excerpt", "")
                        except (TypeError, ValueError):
                            text = ""
                        gold = num(p, "gold_price_toman")
                        for pos, weight, wage, price, raw in eli_rows(text):
                            premium = 100 * (price / (weight * gold) - 1) if gold else None
                            reason = None if gold else "same_observation_site_gold_rate_not_observed"
                            synthetic.append((audit_id, source["product_id"], f"branch-text-row-{pos}-{weight}",
                                source_run, source["observed_at"], p["url"], "in_stock", "branch_inventory_table",
                                price, "exact", "saved_branch_table", weight, "variant", "saved_branch_table", "gr",
                                gold, "same_page_saved_header_rate" if gold else None, wage, 1,
                                "same_variant_row", None, None, premium, int(premium is not None), reason,
                                hashlib.sha256(raw.encode()).hexdigest()))
                    con.executemany("INSERT OR REPLACE INTO pricing_variant_evidence VALUES (" + ",".join("?" * 26) + ")",
                                    synthetic)
                    variant_records.extend(synthetic)
                print(site, "variants", len(variant_records), "variant_valid", sum(x[23] for x in variant_records))
        print(site, len(rows), "valid", sum(r.get("pricing_valid", "").lower() == "true" for r in rows))
        con.close()
    print("audit_id", audit_id)


if __name__ == "__main__":
    main()
