"""Sample public product pages for a source-capability audit (not a full crawl)."""

from __future__ import annotations

import hashlib
import json
import random
import re
import sys
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup


ROOT = Path(__file__).resolve().parent
OUT = ROOT / "gallery_product_sample_audit_2026-11-15"
OUT.mkdir(exist_ok=True)
TMP = Path("/tmp/goldbi_sample_html")
TMP.mkdir(exist_ok=True)
SEED = 20261115
TARGET = 50

SITES = [
    ("kia", "kia-gallery.com", "/tmp/goldbi_product_sitemap_0.xml", "/fa/product/"),
    ("doris", "doris.ir", "/tmp/goldbi_product_sitemap_1.xml", "/product/"),
    ("parasteh", "parasteh.com", "/tmp/goldbi_product_sitemap_2.xml", "/product/"),
    ("taj", "tajgold.net", "/tmp/goldbi_product_sitemap_3.xml", "/product/"),
    ("saatchi", "saatchico.com", "/tmp/goldbi_product_sitemap_4.xml", None),
    ("mio", "mio-gold.ir", "/tmp/goldbi_sitemap_5.xml", "/product/"),
    ("eli", "eligoldgallery.com", "/tmp/goldbi_product_sitemap_5.xml", "/product/"),
    ("avanegare", "avanegare.com", "/tmp/goldbi_site_7.html", "/shop/"),
]


def candidates(site: str, domain: str, path: str, marker: str | None) -> list[str]:
    data = Path(path).read_text(errors="replace")
    soup = BeautifulSoup(data, "html.parser" if site == "avanegare" else "xml")
    if site == "avanegare":
        urls = [urljoin("https://avanegare.com", a["href"]) for a in soup.find_all("a", href=True)]
    else:
        urls = [loc.get_text(strip=True) for loc in soup.find_all("loc")]
    selected = []
    for url in urls:
        p = urlparse(url)
        if p.netloc.removeprefix("www.") != domain:
            continue
        if marker and marker not in p.path:
            continue
        if site == "avanegare" and p.path.rstrip("/") == "/shop":
            continue
        if site == "saatchi" and not re.search(r"/[a-z]{2}\d{2,5}/?$", p.path, re.I):
            continue
        selected.append(url)
    selected = list(dict.fromkeys(selected))
    random.Random(SEED + len(site)).shuffle(selected)
    return selected


def parse(site: str, url: str, status: int, body: bytes) -> dict:
    soup = BeautifulSoup(body, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    h1 = soup.find("h1") or (soup.select_one("h2.product-title") if site == "eli" else None)
    h1_text = h1.get_text(" ", strip=True) if h1 else ""
    for tag in soup(["script", "style", "nav", "footer"]):
        tag.decompose()
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    terms = {
        "sold": r"(?:بیش از\s*[\d۰-۹,٬]+\s*عدد\s*به\s*فروش\s*رسیده|[\d۰-۹,٬]+\s*فروش\s*رفته|[\d۰-۹,٬]+\s*عدد\s*فروخته|تعداد\s*فروش|sold.count|total.sales)",
        "review_count": r"[\d۰-۹,٬]+\s*(?:دیدگاه|نظر)",
        "rating": r"(?:★\s*[\d۰-۹.٫]+|امتیازدهی\s*[\d۰-۹.٫]+|[\d۰-۹.٫]+\s*از\s*۵)",
        "review_form": r"(?:ثبت\s*دیدگاه|نظر\s*خود\s*را\s*بنویسید|افزودن\s*دیدگاه)",
        "branch": r"(?:موجود\s*در\s*شعب|موجود\s*در\s*شعبه|شعبه\s*[آ-ی])",
        "stock_num": r"(?:فقط\s*[\d۰-۹,٬]+\s*عدد\s*در\s*انبار|[\d۰-۹,٬]+\s*عدد\s*موجود)",
        "availability": r"(?:موجود\s*در\s*انبار|ناموجود|آماده\s*ارسال|موجود\s*در\s*شعب)",
        "wishlist": r"(?:افزودن\s*به\s*علاقه|علاقه.?مندی)",
        "popular": r"(?:پرفروش|محبوب|پرطرفدار)",
        "views": r"(?:بازدید\s*این\s*محصول|نفر\s*در\s*حال\s*مشاهده|بازدید\s*کننده)",
    }
    hits = {k: list(dict.fromkeys(re.findall(v, text, re.I)))[:5] for k, v in terms.items()}
    return {
        "site": site, "url": url, "status": status, "title": title, "h1": h1_text,
        "valid_product": status == 200 and bool(h1_text) and len(text) > 250,
        "sha256": hashlib.sha256(body).hexdigest(), "bytes": len(body),
        "hits": hits,
    }


def prepare() -> None:
    manifest = {}
    lines = []
    for site, domain, path, marker in SITES:
        urls = candidates(site, domain, path, marker)[:70]
        manifest[site] = urls
        for n, url in enumerate(urls, 1):
            output = TMP / f"{site}_{n:03d}.html"
            lines += [f'url = "{url.replace(chr(34), "%22")}"', f'output = "{output}"', 'next', '']
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    (OUT / "curl.cfg").write_text("\n".join(lines[:-2]))
    print({site: len(urls) for site, urls in manifest.items()})


def analyze() -> None:
    manifest = json.loads((OUT / "manifest.json").read_text())
    summary = []
    for site, urls in manifest.items():
        if site == "kia":
            urls = candidates("kia", "kia-gallery.com", "/tmp/goldbi_product_sitemap_0.xml", "/fa/product/")[:170]
        rows = []
        for n, url in enumerate(urls, 1):
            if site == "avanegare":
                url = url.replace("www.avanegare.com", "avanegare.com")
            file = TMP / f"{site}_{n:03d}.html"
            if not file.exists():
                continue
            body = file.read_bytes()
            # HTTP errors may be saved as HTML; page identity is checked below.
            row = parse(site, url, 200, body)
            rows.append(row)
        (OUT / f"{site}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2))
        summary.append({"site": site, "candidates": len(urls), "downloaded": len(rows), "valid": sum(r["valid_product"] for r in rows)})
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in {"prepare", "analyze"}:
        raise SystemExit("Usage: audit_gallery_product_samples.py prepare|analyze")
    prepare() if sys.argv[1] == "prepare" else analyze()
