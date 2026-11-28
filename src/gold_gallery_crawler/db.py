"""SQLite storage: immutable run snapshots and raw observations."""

import json
import sqlite3
from pathlib import Path


SCHEMA = """
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS galleries (
 gallery_id TEXT PRIMARY KEY, name TEXT NOT NULL, domain TEXT NOT NULL,
 currency TEXT NOT NULL DEFAULT 'toman', timezone TEXT NOT NULL DEFAULT 'Asia/Tehran'
);
CREATE TABLE IF NOT EXISTS crawl_runs (
 run_id TEXT PRIMARY KEY, gallery_id TEXT NOT NULL REFERENCES galleries(gallery_id),
 started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL,
 discovery_method TEXT, discovered_urls INTEGER, attempted_urls INTEGER DEFAULT 0,
 valid_products INTEGER DEFAULT 0, failed_urls INTEGER DEFAULT 0,
 notes TEXT
);
CREATE TABLE IF NOT EXISTS products (
 product_id TEXT PRIMARY KEY, gallery_id TEXT NOT NULL REFERENCES galleries(gallery_id),
 site_product_id TEXT, sku TEXT, name TEXT, first_seen_at TEXT NOT NULL,
 last_seen_at TEXT NOT NULL, latest_url TEXT, raw_category TEXT
);
CREATE TABLE IF NOT EXISTS product_identity_history (
 gallery_id TEXT NOT NULL, product_id TEXT NOT NULL REFERENCES products(product_id),
 url TEXT NOT NULL, site_product_id TEXT, sku TEXT, first_seen_at TEXT NOT NULL,
 last_seen_at TEXT NOT NULL, confidence TEXT NOT NULL,
 PRIMARY KEY (gallery_id, product_id, url)
);
CREATE TABLE IF NOT EXISTS crawl_discovery (
 run_id TEXT NOT NULL REFERENCES crawl_runs(run_id), url TEXT NOT NULL,
 source_sitemap TEXT, fetch_status TEXT NOT NULL, http_status INTEGER,
 error TEXT, product_id TEXT, fetched_at TEXT,
 PRIMARY KEY (run_id,url)
);
CREATE TABLE IF NOT EXISTS product_snapshots (
 run_id TEXT NOT NULL REFERENCES crawl_runs(run_id), product_id TEXT NOT NULL REFERENCES products(product_id),
 observed_at TEXT NOT NULL, url TEXT NOT NULL, name TEXT NOT NULL,
 listing_status TEXT NOT NULL DEFAULT 'listed', availability TEXT NOT NULL DEFAULT 'unknown',
 availability_raw TEXT, price_toman INTEGER, price_kind TEXT, old_price_toman INTEGER,
 gold_price_toman INTEGER, weight_grams REAL, weight_kind TEXT,
 wage_percent REAL, wage_toman INTEGER, karat TEXT, material TEXT,
 sold_count INTEGER, sold_count_kind TEXT NOT NULL DEFAULT 'missing',
 stock_count INTEGER, rating_value REAL, rating_count INTEGER,
 review_count INTEGER, opinion_count INTEGER, favorite_count INTEGER,
 view_count INTEGER, category_raw TEXT, category_path_json TEXT,
 attributes_json TEXT, image_urls_json TEXT, branch_names_json TEXT,
 payment_options_json TEXT, raw_metrics_json TEXT, source_sha256 TEXT NOT NULL,
 PRIMARY KEY (run_id,product_id)
);
CREATE TABLE IF NOT EXISTS product_variants (
 variant_id TEXT PRIMARY KEY, product_id TEXT NOT NULL REFERENCES products(product_id),
 site_variant_id TEXT, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
 description TEXT
);
CREATE TABLE IF NOT EXISTS variant_snapshots (
 run_id TEXT NOT NULL REFERENCES crawl_runs(run_id), variant_id TEXT NOT NULL REFERENCES product_variants(variant_id),
 observed_at TEXT NOT NULL, availability TEXT NOT NULL DEFAULT 'unknown',
 stock_count INTEGER, stock_raw TEXT, weight_grams REAL, weight_unit_raw TEXT,
 price_toman INTEGER, wage_percent REAL, gold_price_toman INTEGER, attributes_json TEXT,
 PRIMARY KEY (run_id,variant_id)
);
CREATE TABLE IF NOT EXISTS review_observations (
 run_id TEXT NOT NULL REFERENCES crawl_runs(run_id), product_id TEXT NOT NULL REFERENCES products(product_id),
 review_id TEXT NOT NULL, observed_at TEXT NOT NULL, published_at_raw TEXT,
 rating_value REAL, text TEXT, author_display TEXT, helpful_count INTEGER,
 unhelpful_count INTEGER, raw_json TEXT,
 PRIMARY KEY (run_id,product_id,review_id)
);
CREATE TABLE IF NOT EXISTS branch_stock_observations (
 run_id TEXT NOT NULL REFERENCES crawl_runs(run_id), product_id TEXT NOT NULL REFERENCES products(product_id),
 variant_id TEXT, branch_name TEXT NOT NULL, observed_at TEXT NOT NULL,
 availability TEXT NOT NULL DEFAULT 'in_stock', raw_text TEXT,
 PRIMARY KEY (run_id,product_id,variant_id,branch_name)
);
CREATE TABLE IF NOT EXISTS source_capabilities (
 run_id TEXT NOT NULL REFERENCES crawl_runs(run_id), field TEXT NOT NULL,
 observed_products INTEGER NOT NULL, eligible_products INTEGER NOT NULL,
 notes TEXT, PRIMARY KEY (run_id,field)
);
CREATE TABLE IF NOT EXISTS category_map (
 gallery_id TEXT NOT NULL, raw_category TEXT NOT NULL,
 normalized_category TEXT, mapping_version TEXT, first_seen_at TEXT NOT NULL,
 PRIMARY KEY (gallery_id,raw_category)
);
CREATE INDEX IF NOT EXISTS ix_snapshots_product_time ON product_snapshots(product_id,observed_at);
CREATE INDEX IF NOT EXISTS ix_snapshots_category ON product_snapshots(category_raw,availability);
CREATE INDEX IF NOT EXISTS ix_discovery_status ON crawl_discovery(run_id,fetch_status);
"""


def connect(path: Path, site) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=60)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    variant_columns = {row[1] for row in db.execute("PRAGMA table_info(variant_snapshots)")}
    if "gold_price_toman" not in variant_columns:
        db.execute("ALTER TABLE variant_snapshots ADD COLUMN gold_price_toman INTEGER")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=60000")
    db.execute(
        "INSERT INTO galleries(gallery_id,name,domain) VALUES(?,?,?) "
        "ON CONFLICT(gallery_id) DO UPDATE SET name=excluded.name,domain=excluded.domain",
        (site.key, site.name, site.domain),
    )
    db.commit()
    return db


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
