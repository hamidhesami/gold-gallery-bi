"""Build a reproducible, read-only category and popularity report from gallery SQLite runs."""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import html
import json
import os
import re
import sqlite3
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "outputs" / "gallery_bi_v2"
RUNS = {
    "kia": ("کیا", "kia-20261115T170100-4375", "HTML؛ برداشت ناقص و در حال تکمیل است؛ پوشش به URLهای پردازش‌شده محدود می‌شود"),
    "doris": ("درریس", "doris-20261115T170059-7033", "HTML کامل برای URLهای کشف‌شده"),
    "parasteh": ("پرسته", "parasteh-20261115T170848-3642", "HTML؛ شمار بازخورد از API همان روز بر پایه شناسه محصول پیوند خورده"),
    "taj": ("تاج", "taj-20261115T165837-0317", "HTML کامل برای URLهای کشف‌شده"),
    "saatchi": ("ساعتچی", "saatchi-20261115T165841-4525", "HTML؛ نظر و دیدگاه دو برچسب مستقل‌اند"),
    "mio": ("میوگلد", "mio-20261115T171804-3761", "HTML؛ وزن در بسیاری از صفحات ناموجود منتشر نشده است. وزن محصولات پیشنهادیِ صفحه به محصول اصلی نسبت داده نمی‌شود؛ نوع عمدتاً از نام محصول است"),
    "eli": ("الی", "eli-api-20261115T174015-5591", "API کاتالوگ فعال؛ وزن از تنوع‌های HTML هم‌شناسه افزوده شده؛ گزینه‌های خام بالای ۵۰ گرم تا بررسی واحد کنار گذاشته شده‌اند"),
    "avanegare": ("آوانگاره", "avanegare-20261115T170932-6918", "HTML؛ شمار رأی متناقض ۰ از ۵ کنار گذاشته شده"),
    "ora": ("اورا", "ora-20261115T164005-9760", "HTML؛ شمارنده عمومی فروش برای برخی محصولات ثبت می‌شود"),
    "hematite": ("هماتیت", "hematite-20261104", "برداشت مستقل ۴ نوامبر ۲۰۲۶؛ وزن میانگین تنوع‌های فعلی است"),
}
WEIGHT_LABELS = ["<۰٫۲۵", "۰٫۲۵–۰٫۵", "۰٫۵–۰٫۷۵", "۰٫۷۵–۱", "۱–۱٫۵", "۱٫۵–۲", "۲–۳", "۳–۵", "۵+", "نامعلوم"]
WEIGHT_EDGES = [0, .25, .5, .75, 1, 1.5, 2, 3, 5]
HEMATITE_20261104_GOLD_PRICE_TOMAN = 25_940_700
ALIASES = {
    "ي": "ی", "ك": "ک", "‌": " ", "–": " ", "-": " ", "_": " ",
    "&amp;": "&", "&nbsp;": " ",
}


def norm(value: str | None) -> str:
    value = html.unescape(value or "").strip().lower()
    for before, after in ALIASES.items():
        value = value.replace(before, after)
    value = re.sub(r"^(پلاک|دستبند|انگشتر|گوشواره)(?=[a-z0-9۰-۹])", r"\1 ", value)
    value = value.replace("آویزساعت", "آویز ساعت")
    return re.sub(r"\s+", " ", value)


def type_in(text: str, *, anchored: bool) -> str | None:
    text = norm(text)
    if not text:
        return None
    prefix = r"^" if anchored else r"(?:^|\s)"
    patterns = [
        ("non_jewelry", r"(?:کارت هدیه|هودی|تی شرت|لباس|گیفت کارت|عطر|شکلات|کتاب|دستمال گردن|پوشت)"),
        ("bullion", r"(?:شمش|طلای آبشده|طلای آب شده|سکه طلا)"),
        ("watch_charm", r"(?:آویز ساعت|آویز اپل واچ|آویز apple watch|چارم ساعت)"),
        ("piercing", r"(?:گوشواره پیرسینگ|پیرسینگ|ایر کاف|ایرکاف|ear cuff)"),
        ("half_set", r"(?:نیم ست|نیمست)"),
        ("set", r"(?:سرویس|ست طلا|ست زیورآلات|ست و نیم ست|ست ونیم ست)"),
        ("bangle", r"(?:تکپوش|تک پوش|النگو|بنگل|دستبند النگویی)"),
        ("brooch", r"(?:سنجاق سینه|سنجاقفلی|سنجاق قفلی|سنجاق|پین طلا)"),
        ("keychain", r"(?:جاکلیدی|جا کلیدی)"),
        ("anklet", r"(?:پابند|پا بند)"),
        ("earring", r"(?:گوشواره|گوشواره حلقه|گوشواره میخی)"),
        ("ring", r"(?:انگشتر|حلقه ازدواج|حلقه ست|حلقه طلا|حلقه)"),
        ("bracelet", r"(?:دستبند)"),
        ("chain", r"(?:زنجیر)"),
        ("necklace", r"(?:گردنبند|رولباسی|رو لباسی|چوکر|تمیمه)"),
        ("pendant", r"(?:پلاک|آویز گردنبند|آویز بدون زنجیر|آویز تک|آویز طلا|آویز|مدال طلا)"),
        ("other_jewelry", r"(?:چارم|دکمه سردست|دکمه سرآستین|گیره کراوات|گیره کروات|بند عینک|پشت گوشواره|دستانه)"),
    ]
    hits = [code for code, pat in patterns if re.search(prefix + pat + r"(?:\s|$|[،(])", text)]
    # A name like "دستبند با زنجیر" belongs to the first, explicit noun.
    return hits[0] if hits else None


def classify(name: str, raw: str | None, path_json: str | None) -> tuple[str, str, str]:
    name_type = type_in(name, anchored=True)
    if name_type:
        return name_type, "name_prefix", "high"
    try:
        path = json.loads(path_json or "[]")
    except json.JSONDecodeError:
        path = []
    # Prefer explicit product type over gender, collection, campaign and product-name breadcrumbs.
    path_hits = {type_in(str(p), anchored=True) for p in path if norm(str(p)) != norm(name)} - {None}
    if len(path_hits) == 1:
        return path_hits.pop(), "category_path", "medium"
    raw_type = type_in(raw or "", anchored=True)
    if raw_type and (not path_hits or raw_type in path_hits):
        return raw_type, "category_raw", "medium"
    # A single type word anywhere in the name can be used, but is lower confidence.
    fallback = {type_in(w, anchored=True) for w in re.split(r"[،|/()]", norm(name))} - {None}
    if len(fallback) == 1:
        return fallback.pop(), "name_phrase", "low"
    return "unknown", "unresolved", "none"


def facets(name: str, raw: str | None, path_json: str | None, site: str = "") -> dict[str, str]:
    text = norm(" ".join([name or "", raw or "", path_json or ""]))
    audience = "child" if re.search(r"کودک|بچه|نوزاد|دخترانه|پسرانه", text) else "unknown"
    price_position = "economic" if re.search(r"اقتصادی|کم اجرت|بدون اجرت", text) else "unknown"
    strap = "leather" if re.search(r"چرم|چرمی|جیر", text) else "cord" if re.search(r"بافت|بند|نخی", text) else "unknown"
    material = "mixed_or_non_gold" if re.search(r"نقره|استیل|برنج|چوب|هودی", text) else "unknown_or_gold_catalog"
    # Taj sells standalone leather straps in the bracelet category.  A gold
    # colour (طلایی) does not establish that the item contains gold.
    if site == "taj" and "دستبند چرم" in norm(raw) and not re.search(r"(?:^|\s)طلا(?:ی)?(?:\s|$)", norm(name)):
        material = "mixed_or_non_gold"
    return {"audience": audience, "price_position": price_position, "strap": strap, "material_scope": material}


def weight_bin(value: float | None) -> int:
    if value is None or value <= 0:
        return 9
    for i in range(8):
        if WEIGHT_EDGES[i] <= value < WEIGHT_EDGES[i + 1]:
            return i
    return 8


FA_NUM = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫", "01234567890123456789.")


def numeric(value: object) -> float | None:
    if value is None:
        return None
    cleaned = re.sub(r"[^0-9.\-]", "", str(value).translate(FA_NUM).replace("٬", "").replace(",", ""))
    try:
        return float(cleaned)
    except ValueError:
        return None


def first_number(text: str, patterns: list[str]) -> float | None:
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match:
            return numeric(match.group(1))
    return None


def saved_pricing(site: str, row: sqlite3.Row) -> tuple[float | None, str, float | None, str]:
    """Recover pricing fields already visible in the immutable saved page."""
    try:
        raw = json.loads(row["raw_metrics_json"] or "{}")
    except (TypeError, ValueError):
        raw = {}
    text = str(raw.get("text_excerpt") or "")
    gold = numeric(row["gold_price_toman"])
    gold_source = "product_snapshot" if gold else ""
    # Historical crawls used a page-wide wage regex.  Trust only sources that
    # can be tied to the product panel here; variant and WC sources are added
    # later by their own aligned readers.
    wage = numeric(row["wage_percent"]) if site == "ora" else None
    wage_source = "same_product_structured" if wage is not None else ""

    if not gold:
        if site == "parasteh":
            gold = first_number(text, [r"قیمت\s*پرسته\s*[:：]\s*([\d۰-۹,٬]+)"])
            gold_source = "saved_page_site_base" if gold else ""
        elif site == "avanegare":
            rial = first_number(text, [r"هر\s*گرم\s*طلا\s*(?:۱۸|18)\s*عیار\s*[:：]\s*([\d۰-۹,٬]+)\s*ریال"])
            gold = rial / 10 if rial else None
            gold_source = "saved_page_rial_rate_converted" if gold else ""
        else:
            gold = first_number(text, [
                r"(?:نرخ|قیمت)\s*(?:هر\s*)?گرم\s*طلای\s*(?:۱۸|18)\s*عیار\s*[:：]?\s*([\d۰-۹,٬]+)",
                r"قیمت\s*(?:روز\s*)?طلا(?:ی)?(?:\s*(?:۱۸|18)\s*عیار)?\s*[:：]?\s*([\d۰-۹,٬]+)",
            ])
            gold_source = "saved_page_rate" if gold else ""
    if site == "kia":
        try:
            attrs = json.loads(row["attributes_json"] or "{}")
        except (TypeError, ValueError):
            attrs = {}
        wage = numeric(attrs.get("اجرت") or attrs.get("اجرت ساخت")) or numeric(row["wage_percent"])
        wage_source = "same_product_attribute" if wage is not None else ""
    elif site == "saatchi":
        # Bound the match to the product's price panel captured before the
        # related-products list in the saved text.
        panel = text.split("مشاهده جزئیات قیمت", 1)[-1].split("محصولات مشابه", 1)[0]
        wage = first_number(panel, [r"اجرت\s*[:：]\s*([\d۰-۹.,٫]+)\s*(?:٪|%|درصد)"])
        wage_source = "same_product_price_panel" if wage is not None else ""
    return gold, gold_source, wage, wage_source


def corrected_availability(raw_json: str | None, original: str | None,
                           original_raw: str | None) -> tuple[str, str]:
    """Separate on-hand stock from made-to-order and notification states."""
    try:
        text = str(json.loads(raw_json or "{}").get("text_excerpt") or "")
    except (TypeError, ValueError):
        text = ""
    product_area = re.split(r"محصولات مشابه|محصولات پیشنهادی|پرسش و پاسخ", text, maxsplit=1)[0]
    notify_phrases = ("موجود شد خبرم کن", "جهت اطلاع از موجود شدن وارد شوید", "در صورت موجود شدن اطلاع")
    if any(x in product_area for x in notify_phrases):
        return "out_of_stock", "notify_when_available_action"
    if "سفارش ساخت" in product_area and not ("موجود در انبار" in product_area or "آماده ارسال" in product_area):
        return "made_to_order", "made_to_order_without_ready_variant"
    return original or "unknown", original_raw or ""


def variant_financial_rows(con: sqlite3.Connection, run: str) -> dict[str, list[dict]]:
    columns = {r[1] for r in con.execute("PRAGMA table_info(variant_snapshots)")}
    gold_expr = "s.gold_price_toman" if "gold_price_toman" in columns else "NULL"
    rows: dict[str, list[dict]] = defaultdict(list)
    sql = f"""SELECT v.product_id,v.variant_id,s.run_id,s.observed_at,
               s.availability,s.weight_grams,s.weight_unit_raw,s.price_toman,s.wage_percent,
               {gold_expr} AS gold_price_toman,s.attributes_json
               FROM variant_snapshots s JOIN product_variants v ON v.variant_id=s.variant_id
               WHERE s.run_id=?"""
    for item in con.execute(sql, (run,)):
        rows[item["product_id"]].append(dict(item))
    return rows


def eli_table_financials(text: str, gold: float | None) -> tuple[float | None, float | None, int]:
    marker = "خرید وزن اجرت ویژگی متعلقات قیمت موجود در شعبه"
    if marker not in text or not gold:
        return None, None, 0
    segment = text.split(marker, 1)[1].split("کد :", 1)[0]
    row_pattern = re.compile(
        r"([\d۰-۹]+(?:[.٫][\d۰-۹]+)?)\s+([\d۰-۹]+(?:[.٫][\d۰-۹]+)?)\s*%"
        r"(.{0,130}?)(?=(?:[\d۰-۹]+(?:[.٫][\d۰-۹]+)?)\s+[\d۰-۹]+(?:[.٫][\d۰-۹]+)?\s*%|$)"
    )
    wages, premiums = [], []
    for match in row_pattern.finditer(segment):
        weight, wage = numeric(match.group(1)), numeric(match.group(2))
        if weight is None or weight <= 0 or weight > 50:
            continue
        prices = [numeric(x) for x in re.findall(r"[\d۰-۹][\d۰-۹,٬]*\s*تومان", match.group(3))]
        prices = [x for x in prices if x and x > 0]
        if wage is not None:
            wages.append(wage)
        if weight and prices:
            premiums.append(100 * (prices[-1] / (weight * gold) - 1))
    return ((sum(wages) / len(wages)) if wages else None,
            (sum(premiums) / len(premiums)) if premiums else None,
            len(premiums))


def eli_table_weights(text: str) -> list[float]:
    marker = "خرید وزن اجرت ویژگی متعلقات قیمت موجود در شعبه"
    if marker not in text:
        return []
    segment = text.split(marker, 1)[1].split("کد :", 1)[0]
    values = [numeric(m.group(1)) for m in re.finditer(
        r"([\d۰-۹]+(?:[.٫][\d۰-۹]+)?)\s+[\d۰-۹]+(?:[.٫][\d۰-۹]+)?\s*%", segment)]
    return [float(x) for x in values if x is not None and 0 < x <= 50]


def aligned_variant_financials(site: str, items: list[dict], fallback_gold: float | None) -> tuple[float | None, float | None, int, str]:
    wages, premiums, sources = [], [], set()
    for item in items:
        if item.get("availability") != "in_stock":
            continue
        weight, price = numeric(item.get("weight_grams")), numeric(item.get("price_toman"))
        wage = numeric(item.get("wage_percent"))
        gold = numeric(item.get("gold_price_toman")) or fallback_gold
        if wage is not None:
            wages.append(wage)
        if weight and price and gold:
            premiums.append(100 * (price / (weight * gold) - 1))
            if not sources:
                sources.add("aligned_variant")
    return ((sum(wages) / len(wages)) if wages else None,
            (sum(premiums) / len(premiums)) if premiums else None,
            len(premiums), "+".join(sorted(sources)))


def connect(site: str) -> sqlite3.Connection:
    db = ROOT / "gallery_databases" / f"{site}.sqlite3"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=15)
    con.execute("PRAGMA busy_timeout=15000")
    con.row_factory = sqlite3.Row
    return con


def choose_run(site: str, *, api: bool = False) -> tuple[str, str, str]:
    """Use the newest complete run for one source; fall back to the largest partial run."""
    con = connect(site)
    runs = con.execute("SELECT run_id,status,started_at FROM crawl_runs ORDER BY started_at DESC").fetchall()
    candidates = [r for r in runs if ("-api-" in r["run_id"]) == api
                  and "-supplement-" not in r["run_id"]]
    if not candidates:
        raise ValueError(f"No {'API' if api else 'HTML'} run for {site}")
    complete = [r for r in candidates if r["status"] == "complete"]
    if complete:
        selected = complete[0]
    else:
        counts = {r["run_id"]: con.execute(
            "SELECT COUNT(*) FROM product_snapshots WHERE run_id=?", (r["run_id"],)
        ).fetchone()[0] for r in candidates}
        selected = max(candidates, key=lambda r: (counts[r["run_id"]], r["started_at"]))
    result = (selected["run_id"], selected["status"], selected["started_at"])
    con.close()
    return result


def review_text_counts(con: sqlite3.Connection, run: str) -> dict[str, int]:
    return dict(con.execute("SELECT product_id,COUNT(*) FROM review_observations WHERE run_id=? GROUP BY product_id", (run,)))


def variant_weights(con: sqlite3.Connection, run: str, *, max_weight: float | None = None) -> dict[str, float]:
    sql = """SELECT v.product_id,AVG(s.weight_grams) FROM variant_snapshots s
             JOIN product_variants v ON v.variant_id=s.variant_id
             WHERE s.run_id=? AND s.weight_grams>0 AND (? IS NULL OR s.weight_grams<=?)
             GROUP BY v.product_id"""
    return dict(con.execute(sql, (run, max_weight, max_weight)))


def variant_weight_raw(con: sqlite3.Connection, run: str) -> dict[str, str]:
    values: dict[str, list[dict]] = defaultdict(list)
    for product_id, weight, unit in con.execute("""SELECT v.product_id,s.weight_grams,s.weight_unit_raw
        FROM variant_snapshots s JOIN product_variants v ON v.variant_id=s.variant_id
        WHERE s.run_id=? AND s.weight_grams>0 ORDER BY v.product_id,s.variant_id""", (run,)):
        values[product_id].append({"value": weight, "unit_raw": unit})
    return {key: json.dumps(items, ensure_ascii=False, separators=(",", ":")) for key, items in values.items()}


def read_products(site: str, run: str) -> tuple[list[dict], dict]:
    con = connect(site)
    text_counts = review_text_counts(con, run)
    variant_avg = variant_weights(con, run)
    variant_raw = variant_weight_raw(con, run)
    financial_variants = variant_financial_rows(con, run)
    base_id_by_url = dict(con.execute("SELECT url,product_id FROM product_snapshots WHERE run_id=?", (run,)))
    supplemental_rows: dict[str, sqlite3.Row] = {}
    supplemental_run = ""
    if site in {"kia", "parasteh"}:
        supplement = con.execute("""SELECT run_id FROM crawl_runs
            WHERE status='complete' AND run_id LIKE ?
            ORDER BY started_at DESC LIMIT 1""", (f"{site}-supplement-%",)).fetchone()
        if supplement:
            supplemental_run = supplement["run_id"]
            raw_supplemental_rows = list(con.execute(
                "SELECT * FROM product_snapshots WHERE run_id=?", (supplemental_run,)))
            supplement_weights = variant_weights(con, supplemental_run)
            supplement_raw = variant_weight_raw(con, supplemental_run)
            supplement_financials = variant_financial_rows(con, supplemental_run)
            for row in raw_supplemental_rows:
                base_id = base_id_by_url.get(row["url"], row["product_id"])
                supplemental_rows[base_id] = row
                if row["product_id"] in supplement_weights:
                    variant_avg[base_id] = supplement_weights[row["product_id"]]
                if row["product_id"] in supplement_raw:
                    variant_raw[base_id] = supplement_raw[row["product_id"]]
                if row["product_id"] in supplement_financials:
                    financial_variants[base_id] = supplement_financials[row["product_id"]]
    eli_html_weights: dict[str, float] = {}
    eli_html_variant_raw: dict[str, str] = {}
    eli_html_financials: dict[str, list[dict]] = {}
    eli_variant_ids: set[str] = set()
    eli_html_rows: dict[str, sqlite3.Row] = {}
    if site == "eli":
        html_run, _, _ = choose_run("eli")
        # API is the active-product universe; same-ID HTML variants supply weights.
        # Extreme raw options above 50 g are set aside pending unit review.
        eli_html_weights = variant_weights(con, html_run, max_weight=50)
        eli_html_financials = variant_financial_rows(con, html_run)
        eli_html_variant_raw = variant_weight_raw(con, html_run)
        eli_variant_ids = set(eli_html_weights)
        eli_html_rows = {s["product_id"]: s for s in con.execute(
            "SELECT * FROM product_snapshots WHERE run_id=?", (html_run,))}
        # Earlier HTML snapshots retained the options as text but missed the
        # label with a trailing colon. Recover them without editing history.
        for product_id, h in eli_html_rows.items():
            if product_id in eli_html_weights:
                continue
            attrs = json.loads(h["attributes_json"] or "{}")
            raw = attrs.get("وزن") or attrs.get("وزن:") or attrs.get("وزن：") or ""
            values = [float(x.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٫", "0123456789.")))
                      for x in re.findall(r"[\d۰-۹]+(?:[.,٫][\d۰-۹]+)?", raw)]
            valid = [x for x in values if 0 < x <= 50]
            if valid:
                eli_html_weights[product_id] = sum(valid) / len(valid)
    supplemental_reviews: dict[str, int] = {}
    supplemental_wages: dict[str, float] = {}
    if site == "parasteh":
        api_run, _, _ = choose_run("parasteh", api=True)
        supplemental_reviews = {p: n for p, n in con.execute(
            "SELECT product_id,review_count FROM product_snapshots WHERE run_id=? AND review_count IS NOT NULL",
            (api_run,),
        )}
        for api_row in con.execute("SELECT product_id,raw_metrics_json FROM product_snapshots WHERE run_id=?", (api_run,)):
            try:
                wc = json.loads(api_row["raw_metrics_json"] or "{}").get("wc_store", {})
            except (TypeError, ValueError):
                wc = {}
            labels = [str(x.get("name") or "") for x in (wc.get("tags") or []) + (wc.get("categories") or []) if isinstance(x, dict)]
            for label in labels:
                match = re.search(r"([\d۰-۹.,٫]+)\s*(?:٪|%)\s*اجرت", label)
                if match:
                    value = numeric(match.group(1))
                    if value is not None:
                        supplemental_wages[api_row["product_id"]] = value
                        break
    source_rows = con.execute("SELECT * FROM product_snapshots WHERE run_id=?", (run,)).fetchall()
    products = []
    for s in source_rows:
        effective_availability, effective_availability_raw = corrected_availability(
            s["raw_metrics_json"], s["availability"], s["availability_raw"])
        ptype, source, confidence = classify(s["name"], s["category_raw"], s["category_path_json"])
        weight = s["weight_grams"] if s["weight_grams"] and s["weight_grams"] > 0 else variant_avg.get(s["product_id"])
        product_weight_kind = s["weight_kind"] or "unknown"
        weight_source = f"product_snapshot:{s['weight_kind'] or 'unknown'}" if s["weight_grams"] and s["weight_grams"] > 0 else "same_product_variants"
        source_run = run
        source_observed = s["observed_at"]
        source_url = s["url"]
        weight_raw = str(s["weight_grams"]) if s["weight_grams"] and s["weight_grams"] > 0 else ""
        weight_unit_raw = "gram" if weight_raw else ""
        if s["product_id"] in supplemental_rows and s["product_id"] in variant_avg:
            source_run = supplemental_run
            source_observed = supplemental_rows[s["product_id"]]["observed_at"]
            source_url = supplemental_rows[s["product_id"]]["url"]
        if site == "kia" and weight is None:
            ld = json.loads(s["raw_metrics_json"] or "{}").get("jsonld_product") or {}
            m = re.search(r"\bوزن\s*([\d۰-۹.,٫]+)\s*(گرم|gr)\b", str(ld.get("description") or ""))
            if m:
                weight_raw, weight_unit_raw = m.group(1), m.group(2)
                weight = float(weight_raw.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٫", "0123456789.")))
                weight_source = "same_product_jsonld_nominal"
        if weight is not None and weight_source == "same_product_variants":
            weight_raw = variant_raw.get(s["product_id"], "")
            weight_unit_raw = "in_variant_raw"
        if weight is None and s["product_id"] in eli_html_weights:
            weight = eli_html_weights[s["product_id"]]
            h = eli_html_rows[s["product_id"]]
            attrs = json.loads(h["attributes_json"] or "{}")
            weight_raw = eli_html_variant_raw.get(s["product_id"]) or attrs.get("وزن") or attrs.get("وزن:") or attrs.get("وزن：") or str(weight)
            weight_unit_raw = "in_variant_raw" if s["product_id"] in eli_variant_ids else ""  # option labels omit a unit
            weight_source = "same_id_html_variants" if s["product_id"] in eli_variant_ids else "same_id_html_weight_options"
            source_run, source_observed, source_url = html_run, h["observed_at"], h["url"]
        if weight is not None:
            missing_reason = ""
        elif site == "eli":
            missing_reason = "html_product_not_fetched" if s["product_id"] not in eli_html_rows else "weight_not_observed_in_html"
        elif site == "avanegare":
            attrs = json.loads(s["attributes_json"] or "{}")
            raw = str(attrs.get("وزن") or "")
            weight_raw = raw
            missing_reason = "site_says_weight_unknown_or_variable" if "نامعلوم" in raw or "متغیر" in raw else "weight_not_observed_in_saved_page"
        elif site == "taj" and "دستبند چرم" in norm(s["category_raw"]) and not re.search(r"(?:^|\s)طلا(?:ی)?(?:\s|$)", norm(s["name"])):
            missing_reason = "standalone_leather_strap_not_gold_jewelry"
        elif site == "mio" and effective_availability == "out_of_stock":
            missing_reason = "weight_not_observed_in_saved_page_out_of_stock"
        else:
            missing_reason = "weight_not_observed_in_saved_page"
        count = s["review_count"]
        review_source = "site_review_count" if count is not None else ""
        if site == "parasteh" and s["product_id"] in supplemental_reviews:
            count = supplemental_reviews[s["product_id"]]
            review_source = "api_review_count"
        text_n = text_counts.get(s["product_id"], 0)
        if count is None and text_n:
            count = text_n
            review_source = "visible_review_texts"
        if site == "avanegare" and s["rating_value"] == 0:
            # The source's contradictory "0/5 from 1 rating" is not a positive signal.
            count = 0
        gold_price, gold_source, declared_wage, wage_source = saved_pricing(site, s)
        if declared_wage is None and s["product_id"] in supplemental_wages:
            declared_wage = supplemental_wages[s["product_id"]]
            wage_source = "same_product_wc_store_tag"
        variant_wage, variant_premium, variant_pricing_n, variant_pricing_source = aligned_variant_financials(
            site, financial_variants.get(s["product_id"], []), gold_price
        )
        price_observed_any = bool(s["price_toman"]) or any(
            numeric(x.get("price_toman")) for x in financial_variants.get(s["product_id"], []))
        if declared_wage is None and variant_wage is not None:
            declared_wage, wage_source = variant_wage, "aligned_variant_declared"
        effective_premium = variant_premium
        effective_source = variant_pricing_source
        effective_n = variant_pricing_n
        if site == "eli" and s["product_id"] in eli_html_rows:
            html_row = eli_html_rows[s["product_id"]]
            html_gold, html_gold_source, html_wage, html_wage_source = saved_pricing(site, html_row)
            try:
                html_text = json.loads(html_row["raw_metrics_json"] or "{}").get("text_excerpt", "")
            except (TypeError, ValueError):
                html_text = ""
            table_wage, table_premium, table_n, table_source = aligned_variant_financials(
                site, eli_html_financials.get(s["product_id"], []), html_gold
            )
            if table_premium is None:
                table_wage, table_premium, table_n = eli_table_financials(html_text, html_gold)
            price_observed_any = price_observed_any or any(
                numeric(x.get("price_toman")) for x in eli_html_financials.get(s["product_id"], [])) or table_n > 0
            aligned_weights = eli_table_weights(html_text)
            if weight is None and aligned_weights:
                weight = sum(aligned_weights) / len(aligned_weights)
                weight_source = "same_product_branch_table_variants"
                product_weight_kind = "all_variants_mean_for_aggregation"
                weight_raw = json.dumps(aligned_weights, ensure_ascii=False, separators=(",", ":"))
                weight_unit_raw = "gr"
                missing_reason = ""
                source_run, source_observed, source_url = html_run, html_row["observed_at"], html_row["url"]
            gold_price, gold_source = html_gold or gold_price, html_gold_source or gold_source
            if table_wage is not None:
                declared_wage, wage_source = table_wage, "saved_branch_table_declared"
            elif declared_wage is None and html_wage is not None:
                declared_wage, wage_source = html_wage, html_wage_source
            if table_premium is not None:
                effective_premium, effective_n = table_premium, table_n
                effective_source = "saved_branch_table_aligned"
        price_kind = s["price_kind"] or ""
        final_price = s["price_toman"] if price_kind == "exact" and s["price_toman"] and s["price_toman"] > 0 else None
        if effective_premium is None and site not in {"eli", "doris", "ora"} and final_price \
                and weight and weight > 0 and gold_price and gold_price > 0 and source_run == run:
            effective_premium = 100 * (final_price / (weight * gold_price) - 1)
            effective_source, effective_n = "same_product_snapshot", 1
        effective_exclusion_reason = ""
        if site == "mio" and effective_availability == "out_of_stock" and s["price_toman"] and gold_price \
                and abs(s["price_toman"] / gold_price - 1) <= 0.01:
            # Mio repeats the header's per-gram gold rate in product-price
            # metadata on some unavailable pages. It is not a product price.
            effective_premium = None
            effective_source, effective_n = "", 0
            effective_exclusion_reason = "mio_out_of_stock_price_equals_header_gold_rate"
            final_price = None
        elif effective_premium is None and s["price_toman"] and price_kind == "minimum_variant":
            effective_exclusion_reason = "minimum_variant_price_without_aligned_weight"
        elif effective_premium is None and s["price_toman"] and price_kind == "estimated":
            effective_exclusion_reason = "estimated_price_not_final"
        raw_json = s["raw_metrics_json"] or ""
        component_cost = None
        component_details = ""
        if site == "ora":
            try:
                ora_product = json.loads(raw_json or "{}").get("ora_initial_product") or {}
            except (TypeError, ValueError):
                ora_product = {}
            component_cost = numeric(ora_product.get("accessories"))
            component_details = json.dumps({"accessories": component_cost}, ensure_ascii=False) if component_cost is not None else ""
        elif site == "kia":
            additions = []
            for item in financial_variants.get(s["product_id"], []):
                try:
                    item_attrs = json.loads(item.get("attributes_json") or "{}")
                except (TypeError, ValueError):
                    item_attrs = {}
                detail = item_attrs.get("priceDetail") if isinstance(item_attrs.get("priceDetail"), dict) else {}
                value = numeric(detail.get("additive"))
                if value is not None:
                    additions.append(value)
            if additions:
                component_cost = sum(additions) / len(additions)
                component_details = json.dumps({"variant_additive_toman": additions}, ensure_ascii=False,
                                               separators=(",", ":"))
        products.append({
            "site": site, "run_id": run, "product_id": s["product_id"], "name": s["name"], "url": s["url"],
            "category_raw": s["category_raw"] or "", "product_type": ptype, "evidence_source": source,
            "confidence": confidence, "weight_g": weight, "weight_bin": weight_bin(weight),
            "weight_kind": product_weight_kind,
            "weight_source": weight_source if weight is not None else "missing",
            "weight_missing_reason": missing_reason,
            "weight_raw": weight_raw, "weight_unit_raw": weight_unit_raw,
            "weight_source_run_id": source_run, "weight_source_observed_at": source_observed,
            "weight_source_url": source_url,
            "availability": effective_availability, "availability_raw": effective_availability_raw,
            "source_availability": s["availability"] or "unknown",
            "observed_at": s["observed_at"], "review_count": count, "review_source": review_source,
            "review_text_count": text_n, "rating_value": s["rating_value"], "rating_count": s["rating_count"],
            "sold_count": s["sold_count"],
            "price_toman": s["price_toman"], "final_price_toman": final_price,
            "price_observed_any": price_observed_any,
            "price_kind": price_kind, "price_source": "product_snapshot" if s["price_toman"] else "",
            "gold_price_toman": gold_price,
            "gold_price_source": gold_source,
            "declared_wage_percent": declared_wage, "declared_wage_source": wage_source,
            "effective_premium_percent": effective_premium,
            "effective_premium_source": effective_source, "effective_premium_observations": effective_n,
            "effective_premium_exclusion_reason": effective_exclusion_reason,
            "pricing_valid": effective_premium is not None,
            "declared_wage_observed": declared_wage is not None,
            "component_cost_toman": component_cost, "component_details_json": component_details,
            "raw_source_sha256": hashlib.sha256(raw_json.encode()).hexdigest() if raw_json else "",
            **facets(s["name"], s["category_raw"], s["category_path_json"], site),
        })
    con.close()
    return products, {"has_review_metric": any(p["review_count"] is not None for p in products), "has_review_text": bool(text_counts)}


def read_hematite_products() -> tuple[list[dict], dict, str, str]:
    con = connect("hematite")
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    run = None
    started_at = ""
    if "hematite_crawl_runs" in tables:
        chosen = con.execute("""SELECT run_id,started_at FROM hematite_crawl_runs
            WHERE status='complete' AND discovered_urls>=1000
            ORDER BY started_at DESC LIMIT 1""").fetchone()
        if chosen:
            run, started_at = chosen["run_id"], chosen["started_at"]
    if run:
        rows = con.execute("SELECT * FROM product_snapshots WHERE run_id=? ORDER BY snapshot_id", (run,)).fetchall()
    else:
        run = "hematite-20261104"
        rows = con.execute("SELECT * FROM product_snapshots WHERE run_id IS NULL OR run_id='' ORDER BY snapshot_id").fetchall()
    products = []
    for s in rows:
        name, category = s["name"] or "", s["category"] or ""
        ptype, source, confidence = classify(name, category, None)
        try:
            options = json.loads(s["weight_options_json"] or "[]")
        except (TypeError, ValueError):
            options = []
        weights = [float(v["weight_g"]) for v in options
                   if isinstance(v, dict) and isinstance(v.get("weight_g"), (int, float)) and v["weight_g"] > 0]
        weight = s["selected_weight_g"] if s["selected_weight_g"] and s["selected_weight_g"] > 0 else (sum(weights) / len(weights) if weights else None)
        try:
            attributes = json.loads(s["attributes_json"] or "{}")
        except (TypeError, ValueError):
            attributes = {}
        declared_wage = numeric(attributes.get("اجرت"))
        gold_price = numeric(s["gold_price_toman"]) or (HEMATITE_20261104_GOLD_PRICE_TOMAN if run == "hematite-20261104" else None)
        effective_premium = (100 * (s["price_toman"] / (s["selected_weight_g"] * gold_price) - 1)
                             if s["price_toman"] and s["price_toman"] > 0
                             and s["selected_weight_g"] and gold_price else None)
        availability = {"instock": "in_stock", "outofstock": "out_of_stock"}.get(s["availability"], "unknown")
        products.append({
            "site": "hematite", "run_id": run, "product_id": s["internal_product_id"] or s["code"] or s["url"],
            "name": name, "url": s["url"], "category_raw": category,
            "product_type": ptype, "evidence_source": source, "confidence": confidence,
            "weight_g": weight, "weight_bin": weight_bin(weight),
            "weight_kind": "selected" if s["selected_weight_g"] else "all_variants" if weights else "missing",
            "weight_source": "selected_weight" if s["selected_weight_g"] else "weight_options_mean" if weights else "missing",
            "weight_missing_reason": "" if weight is not None else "weight_options_empty_out_of_stock" if availability == "out_of_stock" else "weight_options_empty",
            "weight_raw": str(s["selected_weight_g"]) if s["selected_weight_g"] else s["weight_options_json"] or "",
            "weight_unit_raw": "gram" if weight is not None else "",
            "weight_source_run_id": run, "weight_source_observed_at": s["fetched_at"],
            "weight_source_url": s["url"], "observed_at": s["fetched_at"],
            "availability": availability, "availability_raw": s["availability"] or "",
            "source_availability": availability,
            "review_count": s["review_count"],
            "review_source": "site_review_count" if s["review_count"] is not None else "",
            "review_text_count": 0, "rating_value": s["rating"], "rating_count": None,
            "sold_count": s["sold_count"], "price_toman": s["price_toman"],
            "price_observed_any": bool(s["price_toman"]),
            "final_price_toman": s["price_toman"], "price_kind": "exact" if s["price_toman"] else "",
            "price_source": "product_snapshot" if s["price_toman"] else "",
            "gold_price_toman": gold_price, "gold_price_source": "same_page_site_rate" if run != "hematite-20261104" else "hematite_run_rate_20261104",
            "declared_wage_percent": declared_wage,
            "declared_wage_source": "published_attribute" if declared_wage is not None else "",
            "effective_premium_percent": effective_premium,
            "effective_premium_source": "same_selected_variant" if effective_premium is not None else "",
            "effective_premium_observations": 1 if effective_premium is not None else 0,
            "effective_premium_exclusion_reason": "" if effective_premium is not None else
                "price_without_selected_variant_weight" if s["price_toman"] else "",
            "pricing_valid": effective_premium is not None,
            "declared_wage_observed": declared_wage is not None,
            "component_cost_toman": numeric(attributes.get("extra_price")),
            "component_details_json": s["pricing_components_json"] or "",
            "raw_source_sha256": hashlib.sha256((s["raw_text"] or "").encode()).hexdigest() if s["raw_text"] else "",
            **facets(name, category, None, "hematite"),
        })
    last_fetch = started_at or max((s["fetched_at"] for s in rows), default="")
    con.close()
    return products, {"has_review_metric": any(p["review_count"] is not None for p in products), "has_review_text": False}, last_fetch, run


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    taxonomy = list(csv.DictReader((ROOT / "config" / "product_type_order_v2.csv").open(encoding="utf-8")))
    ids = [r["product_type"] for r in taxonomy if r["scope"] in ("jewelry", "review")]
    labels = {r["product_type"]: r["label_fa"] for r in taxonomy}
    all_products: list[dict] = []
    sites = []
    for site, (label, _baseline_run, note) in RUNS.items():
        if site == "hematite":
            products, caps, started_at, run = read_hematite_products()
            status = "complete"
            discovered_urls = len(products)
        else:
            run, status, started_at = choose_run(site, api=(site == "eli"))
            products, caps = read_products(site, run)
            con = connect(site)
            discovered_urls = con.execute("SELECT discovered_urls FROM crawl_runs WHERE run_id=?", (run,)).fetchone()[0]
            con.close()
        all_products += products
        eligible = [p for p in products if p["product_type"] in ids and p["material_scope"] != "mixed_or_non_gold"]
        in_stock = [p for p in eligible if p["availability"] == "in_stock"]
        in_stock_weight_known = sum(p["weight_bin"] != 9 for p in in_stock)
        in_stock_heavy_known = sum(6 <= p["weight_bin"] <= 8 for p in in_stock)
        declared_wage_products = sum(p["declared_wage_percent"] is not None for p in eligible)
        effective_premium_products = sum(p["effective_premium_percent"] is not None for p in eligible)
        sites.append({"site": site, "label": label, "run_id": run, "run_status": status,
                      "discovered_urls": discovered_urls, "processed_urls": len(products),
                      "started_at": started_at, "note": note,
                      "all": len(products), "eligible": len(eligible),
                      "in_all": sum(p["availability"] == "in_stock" for p in products),
                      "out_all": sum(p["availability"] == "out_of_stock" for p in products),
                      "made_to_order_all": sum(p["availability"] == "made_to_order" for p in products),
                      "stock_unknown_all": sum(p["availability"] not in ("in_stock", "out_of_stock", "made_to_order") for p in products),
                      "mixed_or_non_gold": sum(p["material_scope"] == "mixed_or_non_gold" for p in products),
                      "typed": sum(p["product_type"] != "unknown" for p in eligible),
                      "weight": sum(p["weight_bin"] != 9 for p in eligible),
                      "in": sum(p["availability"] == "in_stock" for p in eligible),
                      "in_stock_weight_known": in_stock_weight_known,
                      "in_stock_heavy_known": in_stock_heavy_known,
                      "in_stock_heavy_share_min": 100 * in_stock_heavy_known / len(in_stock) if in_stock else 0,
                      "reviewed": sum((p["review_count"] or 0) > 0 for p in eligible),
                      "declared_wage_products": declared_wage_products,
                      "effective_premium_products": effective_premium_products,
                      "effective_premium_coverage_percent": round(100 * effective_premium_products / len(eligible), 1) if eligible else 0,
                      "out": sum(p["availability"] == "out_of_stock" for p in eligible),
                      "made_to_order": sum(p["availability"] == "made_to_order" for p in eligible),
                      "stock_unknown": sum(p["availability"] not in ("in_stock", "out_of_stock", "made_to_order") for p in eligible),
                      "out_scope_observed": site != "eli",
                      "made_to_order_scope_observed": site != "eli",
                      **caps})
    # Rank by the observed minimum share of available products weighing at least 2 g.
    # Unknown weights remain in the denominator; Ora is a fixed final panel.
    sites.sort(key=lambda s: (s["site"] == "ora", -s["in_stock_heavy_share_min"], s["site"]))
    with (OUT / "product_classification.csv").open("w", encoding="utf-8-sig", newline="") as f:
        cols = ["site", "run_id", "product_id", "name", "url", "category_raw", "product_type", "evidence_source",
                "confidence", "weight_g", "weight_bin", "weight_kind", "weight_source", "weight_missing_reason", "weight_raw", "weight_unit_raw",
                "weight_source_run_id", "weight_source_observed_at", "weight_source_url", "observed_at",
                "availability", "availability_raw", "source_availability", "review_count", "review_source",
                "review_text_count", "price_toman", "final_price_toman", "price_observed_any", "price_kind", "price_source",
                "gold_price_toman", "gold_price_source", "declared_wage_percent", "declared_wage_observed",
                "declared_wage_source", "component_cost_toman", "component_details_json",
                "effective_premium_percent", "pricing_valid", "raw_source_sha256",
                "effective_premium_source", "effective_premium_observations",
                "effective_premium_exclusion_reason",
                "audience", "price_position", "strap", "material_scope"]
        writer = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(all_products)
    with (OUT / "inventory_status_corrections.csv").open("w", encoding="utf-8-sig", newline="") as f:
        fields = ["site", "run_id", "product_id", "name", "url", "source_availability",
                  "corrected_availability", "correction_evidence"]
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for p in all_products:
            if p["availability"] != p["source_availability"]:
                writer.writerow({"site": p["site"], "run_id": p["run_id"], "product_id": p["product_id"],
                                 "name": p["name"], "url": p["url"],
                                 "source_availability": p["source_availability"],
                                 "corrected_availability": p["availability"],
                                 "correction_evidence": p["availability_raw"]})

    data = {"generated_at_tehran": dt.datetime.now(ZoneInfo("Asia/Tehran")).isoformat(timespec="seconds"),
            "taxonomy_order_version": "2.1",
            "taxonomy": [{"id": k, "label": labels[k]} for k in ids], "weight_labels": WEIGHT_LABELS,
            "sites": sites, "matrices": {}, "matrices_by_availability": {}, "scope_counts": {}, "top": {}}
    for site_info in sites:
        site = site_info["site"]
        ps = [p for p in all_products if p["site"] == site and p["product_type"] in ids
              and p["material_scope"] != "mixed_or_non_gold"]
        data["matrices_by_availability"][site] = {}
        data["scope_counts"][site] = {}
        for scope in ("all", "in_stock", "out_of_stock", "made_to_order"):
            scoped = [p for p in ps if scope == "all" or p["availability"] == scope]
            scope_observed = not (site == "eli" and scope in ("out_of_stock", "made_to_order"))
            data["scope_counts"][site][scope] = {"n": len(scoped), "weight": sum(p["weight_bin"] != 9 for p in scoped),
                                                   "observed": scope_observed}
            cells = defaultdict(list)
            for p in scoped:
                cells[(p["product_type"], p["weight_bin"])].append(p)
            matrices = {}
            for metric in ("products", "inventory_share", "declared_wage_avg", "effective_premium_avg",
                           "reviewed", "review_share", "out_count", "out_share", "reviewed_out"):
                matrix = []
                for k in ids:
                    row = []
                    for b in range(10):
                        group = cells[(k, b)]
                        n = len(group)
                        reviewed = sum((p["review_count"] or 0) > 0 for p in group)
                        known_stock = sum(p["availability"] in ("in_stock", "out_of_stock") for p in group)
                        out = sum(p["availability"] == "out_of_stock" for p in group)
                        declared_wages = [p["declared_wage_percent"] for p in group
                                          if p["declared_wage_percent"] is not None]
                        effective_premiums = [p["effective_premium_percent"] for p in group
                                              if p["effective_premium_percent"] is not None]
                        values = {
                            "products": n,
                            "inventory_share": round(100 * n / len(scoped), 2)
                            if scope in ("in_stock", "made_to_order") and scoped else None,
                            "declared_wage_avg": round(sum(declared_wages) / len(declared_wages), 2)
                            if declared_wages else None,
                            "effective_premium_avg": round(sum(effective_premiums) / len(effective_premiums), 2)
                            if effective_premiums else None,
                            "reviewed": reviewed if site_info["has_review_metric"] else None,
                            "review_share": round(100 * reviewed / n, 1) if n and site_info["has_review_metric"] else None,
                            "out_count": out if known_stock else None,
                            "out_share": round(100 * out / known_stock, 1) if known_stock else None,
                            "reviewed_out": sum((p["review_count"] or 0) > 0 and p["availability"] == "out_of_stock" for p in group)
                            if site_info["has_review_metric"] and known_stock else None,
                        }
                        if site == "eli":
                            # API lists active products only; zero out-of-stock is not a measured zero.
                            for key in ("out_count", "out_share", "reviewed_out"):
                                values[key] = None
                        contributor_count = (len(declared_wages) if metric == "declared_wage_avg"
                                             else len(effective_premiums) if metric == "effective_premium_avg" else n)
                        row.append({"v": values[metric] if scope_observed else None, "n": n,
                                    "metric_n": contributor_count, "known_stock": known_stock,
                                    "reviewed": reviewed, "out": out})
                    matrix.append(row)
                matrices[metric] = matrix
            data["matrices_by_availability"][site][scope] = matrices
        data["matrices"][site] = data["matrices_by_availability"][site]["all"]
        top = sorted((p for p in ps if (p["review_count"] or 0) > 0),
                     key=lambda p: (-(p["review_count"] or 0), -(p["rating_count"] or 0), p["name"]))[:15]
        data["top"][site] = [{"name": p["name"], "url": p["url"], "type": labels[p["product_type"]],
                              "count": p["review_count"], "source": p["review_source"],
                              "availability": p["availability"]} for p in top]

    data_json = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    template = (ROOT / "gallery_bi_all_template.html").read_text(encoding="utf-8")
    document = template.replace("__REPORT_DATA__", data_json.replace("</", "<\\/"))
    for name, content in (("report_data.json", data_json), ("gallery_comparison_report.html", document)):
        temp = OUT / (name + ".tmp")
        temp.write_text(content, encoding="utf-8")
        os.replace(temp, OUT / name)
    with (OUT / "coverage_summary.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(sites[0]))
        w.writeheader()
        w.writerows(sites)
    eli_con = connect("eli")
    eli_anomalies = {r[0] for r in eli_con.execute("""SELECT DISTINCT v.product_id FROM variant_snapshots s
        JOIN product_variants v ON v.variant_id=s.variant_id WHERE s.weight_grams>50""")}
    eli_con.close()
    with (OUT / "weight_coverage_by_availability.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["site", "scope", "scope_observed", "products", "weight_known", "weight_unknown", "coverage_percent", "needs_extraction_review", "missing_reasons_json", "unit_anomaly_products"])
        w.writeheader()
        for site, scopes in data["scope_counts"].items():
            for scope, counts in scopes.items():
                n, known = counts["n"], counts["weight"]
                scoped = [p for p in all_products if p["site"] == site and p["product_type"] in ids
                          and p["material_scope"] != "mixed_or_non_gold" and (scope == "all" or p["availability"] == scope)]
                reasons = Counter(p["weight_missing_reason"] for p in scoped if p["weight_missing_reason"])
                w.writerow({"site": site, "scope": scope, "scope_observed": counts["observed"], "products": n if counts["observed"] else None, "weight_known": known if counts["observed"] else None,
                            "weight_unknown": n-known if counts["observed"] else None, "coverage_percent": round(100*known/n, 1) if n and counts["observed"] else None,
                            "needs_extraction_review": not counts["observed"] or bool(n and known/n < .95),
                            "missing_reasons_json": json.dumps(reasons, ensure_ascii=False, sort_keys=True),
                            "unit_anomaly_products": sum(p["product_id"] in eli_anomalies for p in scoped) if site == "eli" else 0})
    with (OUT / "pricing_coverage.csv").open("w", encoding="utf-8-sig", newline="") as f:
        fields = ["site", "eligible_products", "price_observed", "weight_observed", "site_gold_rate_observed",
                  "declared_wage_observed", "effective_premium_products", "effective_premium_coverage_percent",
                  "gold_rate_sources_json", "wage_sources_json", "premium_sources_json"]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for site_info in sites:
            site = site_info["site"]
            ps = [p for p in all_products if p["site"] == site and p["product_type"] in ids
                  and p["material_scope"] != "mixed_or_non_gold"]
            w.writerow({
                "site": site, "eligible_products": len(ps),
                "price_observed": sum(bool(p["price_observed_any"]) for p in ps),
                "weight_observed": sum(p["weight_bin"] != 9 for p in ps),
                "site_gold_rate_observed": sum(bool(p["gold_price_toman"]) for p in ps),
                "declared_wage_observed": sum(p["declared_wage_percent"] is not None for p in ps),
                "effective_premium_products": sum(p["effective_premium_percent"] is not None for p in ps),
                "effective_premium_coverage_percent": round(100 * sum(p["effective_premium_percent"] is not None for p in ps) / len(ps), 1) if ps else 0,
                "gold_rate_sources_json": json.dumps(Counter(p["gold_price_source"] for p in ps if p["gold_price_source"]), ensure_ascii=False, sort_keys=True),
                "wage_sources_json": json.dumps(Counter(p["declared_wage_source"] for p in ps if p["declared_wage_source"]), ensure_ascii=False, sort_keys=True),
                "premium_sources_json": json.dumps(Counter(p["effective_premium_source"] for p in ps if p["effective_premium_source"]), ensure_ascii=False, sort_keys=True),
            })
    with (OUT / "pricing_exclusions.csv").open("w", encoding="utf-8-sig", newline="") as f:
        fields = ["site", "product_id", "name", "url", "availability", "price_toman", "weight_g",
                  "gold_price_toman", "exclusion_reason"]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for p in all_products:
            if p["effective_premium_exclusion_reason"]:
                w.writerow({"site": p["site"], "product_id": p["product_id"], "name": p["name"],
                            "url": p["url"], "availability": p["availability"],
                            "price_toman": p["price_toman"], "weight_g": p["weight_g"],
                            "gold_price_toman": p["gold_price_toman"],
                            "exclusion_reason": p["effective_premium_exclusion_reason"]})
    with (OUT / "high_premium_product_audit.csv").open("w", encoding="utf-8-sig", newline="") as f:
        fields = ["site", "product_id", "name", "url", "run_id", "observed_at", "variant_scope",
                  "final_price_toman", "weight_g", "site_gold_price_toman_per_g",
                  "effective_premium_percent", "premium_source", "review_status", "raw_source_sha256"]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for p in sorted((x for x in all_products if x["effective_premium_percent"] is not None
                         and float(x["effective_premium_percent"]) > 40),
                        key=lambda x: (x["site"], -float(x["effective_premium_percent"]))):
            premium = float(p["effective_premium_percent"])
            w.writerow({"site": p["site"], "product_id": p["product_id"], "name": p["name"],
                        "url": p["url"], "run_id": p["run_id"], "observed_at": p["observed_at"],
                        "variant_scope": p["effective_premium_source"],
                        "final_price_toman": p["final_price_toman"], "weight_g": p["weight_g"],
                        "site_gold_price_toman_per_g": p["gold_price_toman"],
                        "effective_premium_percent": round(premium, 4),
                        "premium_source": p["effective_premium_source"],
                        "review_status": "manual_source_review_required" if premium > 200 else "formula_reviewed",
                        "raw_source_sha256": p["raw_source_sha256"]})
    with (OUT / "pricing_intentionally_null.csv").open("w", encoding="utf-8-sig", newline="") as f:
        fields = ["site", "product_id", "url", "field", "reason"]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for p in all_products:
            nulls = []
            if p["final_price_toman"] is None:
                nulls.append(("final_price_toman", p["effective_premium_exclusion_reason"] or "not_published_or_not_final"))
            if p["declared_wage_percent"] is None:
                nulls.append(("declared_wage_percent", "not_explicitly_published_for_same_product_or_variant"))
            if p["gold_price_toman"] is None:
                nulls.append(("site_gold_price_toman_per_g", "not_observed_in_saved_source"))
            if p["effective_premium_percent"] is None:
                nulls.append(("effective_premium_percent", p["effective_premium_exclusion_reason"] or "required_aligned_fields_missing"))
            for field, reason in nulls:
                w.writerow({"site": p["site"], "product_id": p["product_id"], "url": p["url"],
                            "field": field, "reason": reason})
    with (OUT / "high_premium_cell_audit.csv").open("w", encoding="utf-8-sig", newline="") as f:
        fields = ["site", "gallery", "category", "weight_band", "cell_mean_percent", "product_count",
                  "median_percent", "min_percent", "max_percent", "products_over_80", "products_over_100",
                  "products_over_200", "review_status", "example_products_json"]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for site_info in sites:
            site = site_info["site"]
            matrix = data["matrices_by_availability"][site]["all"]["effective_premium_avg"]
            eligible = [p for p in all_products if p["site"] == site and p["product_type"] in ids
                        and p["material_scope"] != "mixed_or_non_gold"]
            for i, product_type in enumerate(ids):
                for band in range(10):
                    cell = matrix[i][band]
                    if cell["v"] is None or cell["v"] <= 40:
                        continue
                    group = [p for p in eligible if p["product_type"] == product_type and p["weight_bin"] == band
                             and p["effective_premium_percent"] is not None]
                    values = sorted(float(p["effective_premium_percent"]) for p in group)
                    if not values:
                        continue
                    if max(values) > 200:
                        status = "manual_review_source_value_over_200"
                    elif len(values) < 3:
                        status = "small_sample_manual_review"
                    else:
                        status = "plausible_fixed_cost_or_components_reviewed"
                    examples = sorted(group, key=lambda p: -float(p["effective_premium_percent"]))[:5]
                    w.writerow({"site": site, "gallery": site_info["label"], "category": labels[product_type],
                                "weight_band": WEIGHT_LABELS[band], "cell_mean_percent": cell["v"],
                                "product_count": len(values), "median_percent": round(statistics.median(values), 2),
                                "min_percent": round(min(values), 2), "max_percent": round(max(values), 2),
                                "products_over_80": sum(v > 80 for v in values),
                                "products_over_100": sum(v > 100 for v in values),
                                "products_over_200": sum(v > 200 for v in values), "review_status": status,
                                "example_products_json": json.dumps([
                                    {"name": p["name"], "url": p["url"],
                                     "premium_percent": round(float(p["effective_premium_percent"]), 2)}
                                    for p in examples], ensure_ascii=False)})
    print("Wrote", OUT / "gallery_comparison_report.html")
    for s in sites:
        print(s["site"], "all", s["all"], "eligible", s["eligible"], "typed", s["typed"],
              "weight", s["weight"], "reviewed", s["reviewed"], "mixed/non-gold", s["mixed_or_non_gold"])


if __name__ == "__main__":
    main()
