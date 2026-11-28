"""Validate PRICING_EXTRACTION_HANDOFF_FA.md and retain review samples."""

from __future__ import annotations

import csv
import datetime as dt
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs/gallery_bi_v2"
DB = ROOT / "gallery_databases"


def main() -> None:
    products = list(csv.DictReader((OUT / "product_classification.csv").open(encoding="utf-8-sig")))
    high = list(csv.DictReader((OUT / "high_premium_product_audit.csv").open(encoding="utf-8-sig")))
    sites = sorted({r["site"] for r in products})
    bad_mio = [r for r in products if r["site"] == "mio" and r["availability"] == "out_of_stock"
               and r["final_price_toman"] and r["gold_price_toman"]
               and abs(float(r["final_price_toman"]) / float(r["gold_price_toman"]) - 1) <= .01]
    generic_wage = [r for r in products if r["declared_wage_source"] in {"saved_page_declared", "product_snapshot"}]
    invalid_min = [r for r in products if r["price_kind"] == "minimum_variant"
                   and r["pricing_valid"] == "True" and r["effective_premium_source"] == "same_product_snapshot"]
    source_high = [r for r in products if r["effective_premium_percent"]
                   and float(r["effective_premium_percent"]) > 40]
    high_over_200_ok = all(r["review_status"] == "manual_source_review_required"
                           for r in high if float(r["effective_premium_percent"]) > 200)
    audit_ids = set()
    variant_valid = 0
    for site in sites:
        con = sqlite3.connect(DB / f"{site}.sqlite3")
        audit_id = con.execute("SELECT audit_id FROM pricing_audit_runs ORDER BY created_at_utc DESC LIMIT 1").fetchone()[0]
        audit_ids.add(audit_id)
        try:
            variant_valid += con.execute("SELECT COUNT(*) FROM pricing_variant_evidence WHERE audit_id=? AND pricing_valid=1", (audit_id,)).fetchone()[0]
        except sqlite3.OperationalError:
            pass
        con.close()

    samples = []
    for site in sites:
        candidate = next((r for r in products if r["site"] == site and r["raw_source_sha256"]), None)
        if not candidate:
            continue
        con = sqlite3.connect(DB / f"{site}.sqlite3")
        con.row_factory = sqlite3.Row
        if site == "hematite":
            row = con.execute("""SELECT fetched_at AS observed_at,url,raw_text AS raw_payload
                FROM product_snapshots WHERE run_id=? AND
                (internal_product_id=? OR code=? OR url=?) LIMIT 1""",
                (candidate["run_id"], candidate["product_id"], candidate["product_id"], candidate["product_id"])).fetchone()
        else:
            row = con.execute("""SELECT observed_at,url,raw_metrics_json AS raw_payload
                FROM product_snapshots WHERE run_id=? AND product_id=? LIMIT 1""",
                (candidate["run_id"], candidate["product_id"])).fetchone()
            if row is None and site == "eli":
                row = con.execute("""SELECT observed_at,url,raw_metrics_json AS raw_payload
                    FROM product_snapshots WHERE product_id=? ORDER BY observed_at DESC LIMIT 1""",
                    (candidate["product_id"],)).fetchone()
        con.close()
        if row:
            samples.append({"site": site, "product_id": candidate["product_id"], "url": row["url"],
                            "observed_at": row["observed_at"], "raw_source_sha256": candidate["raw_source_sha256"],
                            "raw_payload_sample": (row["raw_payload"] or "")[:20000]})
    with (OUT / "pricing_raw_evidence_samples.jsonl").open("w", encoding="utf-8") as handle:
        for sample in samples:
            handle.write(json.dumps(sample, ensure_ascii=False, separators=(",", ":")) + "\n")

    checks = [
        ("نرخ سربرگ میو به‌عنوان قیمت محصول", not bad_mio, f"رکورد خطادار: {len(bad_mio)}"),
        ("اجرت از متن عمومی صفحه", not generic_wage, f"منبع نامعتبر: {len(generic_wage)}"),
        ("حداقل قیمت بدون وزن متناظر", not invalid_min, f"رکورد نامعتبر وارد شاخص: {len(invalid_min)}"),
        ("پوشش همه گالری‌ها", len(sites) == 10, f"تعداد گالری: {len(sites)}"),
        ("ممیزی همه محصولات بالای ۴۰٪", len(source_high) == len(high), f"مبدأ: {len(source_high)}، ممیزی: {len(high)}"),
        ("علامت بررسی دستی بالای ۲۰۰٪", high_over_200_ok, f"تعداد بالای ۲۰۰٪: {sum(float(r['effective_premium_percent']) > 200 for r in high)}"),
        ("audit_id مشترک در SQLiteها", len(audit_ids) == 1, ", ".join(sorted(audit_ids))),
        ("نمونه خام برای هر parser", len(samples) == len(sites), f"نمونه: {len(samples)} از {len(sites)}"),
    ]
    lines = ["# گزارش پذیرش اصلاح استخراج قیمت", "",
             f"زمان اجرا (UTC): {dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}", "",
             "## نتیجه کنترل‌ها", ""]
    lines += [f"- {'قبول' if ok else 'رد'} — {name}: {detail}" for name, ok, detail in checks]
    lines += ["", "## نکات پوشش", "",
              f"- مشاهده معتبر تنوعی در SQLite: {variant_valid:,}",
              "- درریس: payload تو در تو به ردیف تنوع حل شده و فقط ردیف‌های دارای قیمت، وزن و نرخ هم‌مشاهده معتبرند.",
              "- هماتیت: وزن انتخاب‌شده فقط در صورت تطبیق یکتای قیمت منتشرشده با فرمول خود سایت معتبر است؛ میانگین وزن گزینه‌ها برای پریمیوم استفاده نشده است.",
              "- قیمت تخمینی و قیمت حداقل تنوع فقط به‌عنوان داده خام حفظ شده‌اند.",
              "- جدول pricing_evidence خلاصه محصول و pricing_variant_evidence شواهد ردیف تنوع را نگه می‌دارند.", ""]
    (OUT / "PRICING_ACCEPTANCE_REPORT_FA.md").write_text("\n".join(lines), encoding="utf-8")
    failed = [name for name, ok, _ in checks if not ok]
    print("checks", len(checks), "failed", failed)
    print("samples", len(samples), "audit_ids", audit_ids)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
