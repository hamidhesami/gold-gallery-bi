"""Site-aware parsers. Unknown values remain None; raw evidence is retained."""

from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup


FA = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def number(value, integer=False):
    if value is None:
        return None
    x = str(value).translate(FA).replace("٬", "").replace("٫", ".").replace(",", "").replace(" ", "")
    x = re.sub(r"[^\d.\-]", "", x)
    try:
        result = float(x)
        return int(result) if integer else result
    except ValueError:
        return None


def match_num(text, pattern, integer=True):
    m = re.search(pattern, text, re.I)
    return number(m.group(1), integer) if m else None


def tidy(text):
    return re.sub(r"\s+", " ", text or "").strip()


def meta(soup, name):
    tag = soup.find("meta", attrs={"name": name}) or soup.find("meta", attrs={"property": name})
    return tag.get("content") if tag else None


def flatten_ld(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from flatten_ld(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from flatten_ld(v)


def ld_data(soup):
    blocks = []
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            blocks.append(json.loads(tag.string or tag.get_text()))
        except (ValueError, TypeError):
            continue
    nodes = [x for b in blocks for x in flatten_ld(b)]
    products = [x for x in nodes if "Product" in str(x.get("@type", ""))]
    crumbs = []
    for x in nodes:
        if "BreadcrumbList" in str(x.get("@type", "")):
            for item in x.get("itemListElement", []):
                if isinstance(item, dict):
                    node = item.get("item") or item
                    name = node.get("name") if isinstance(node, dict) else item.get("name")
                    if name:
                        crumbs.append(tidy(name))
    return products[0] if products else {}, list(dict.fromkeys(crumbs)), blocks


def visible_text(soup):
    clone = BeautifulSoup(str(soup), "html.parser")
    for tag in clone(["script", "style", "nav", "footer", "noscript"]):
        tag.decompose()
    return tidy(clone.get_text(" ", strip=True))


def attr_pairs(soup):
    found = {}
    for row in soup.select("tr")[:100]:
        cells = row.find_all(["th", "td"], recursive=False)
        if len(cells) >= 2:
            key = tidy(cells[0].get_text(" ", strip=True))
            val = tidy(cells[1].get_text(" ", strip=True))
            if key and val and len(key) < 80 and len(val) < 300:
                found.setdefault(key, val)
    for dt in soup.select("dt")[:50]:
        dd = dt.find_next_sibling("dd")
        if dd:
            key, val = tidy(dt.get_text(" ", strip=True)), tidy(dd.get_text(" ", strip=True))
            if key and val and len(key) < 80 and len(val) < 300:
                found.setdefault(key, val)
    return found


def parsed_reviews(soup, site):
    selectors = {
        "kia": ".product-comment",
        "parasteh": ".comment_container",
        "taj": ".comment-row",
        "saatchi": ".product-review-item, .product-reviews-item, .review-card",
        "mio": ".comment-item:not(.noitem)",
        "eli": ".comment_container",
        "avanegare": ".comment_container",
    }
    selector = selectors.get(site)
    if not selector:
        return []
    out, seen = [], set()
    for node in soup.select(selector)[:100]:
        if site == "taj":
            body = node.select_one(".comment-txt")
            text = tidy(body.get_text(" ", strip=True)) if body else ""
            author = node.select_one(".name-col .name")
            date = node.select_one(".name-col .date")
            stars = node.select_one(".name-col .stars")
            star_class = " ".join(stars.get("class", [])) if stars else ""
            rating = match_num(star_class, r"star-(\d)", True)
            like = node.select_one(".like .count")
            unlike = node.select_one(".unlike .count")
        else:
            text = tidy(node.get_text(" ", strip=True))
            author = date = None
            rating = None
            like = unlike = None
        if len(text) < 8 or len(text) > 5000:
            continue
        parent_review = node.find_parent("li", class_="review") if site in {"parasteh", "eli", "avanegare"} else None
        rid = node.get("id") or (parent_review.get("id") if parent_review else None) or hashlib.sha256(text.encode()).hexdigest()[:20]
        if rid in seen:
            continue
        seen.add(rid)
        out.append({"id": rid, "text": text,
                    "published_at_raw": tidy(date.get_text(" ", strip=True)) if date else None,
                    "rating_value": rating,
                    "author_display": tidy(author.get_text(" ", strip=True)) if author else None,
                    "helpful_count": number(like.get_text(" ", strip=True), True) if like else None,
                    "unhelpful_count": number(unlike.get_text(" ", strip=True), True) if unlike else None})
    return out


def doris_variants(soup):
    # Next.js streamed payload stores object keys and values in an indexed array.
    script = next((x.get_text() for x in soup.find_all("script") if "streamController.enqueue" in x.get_text()), None)
    if not script:
        return []
    m = re.search(r'enqueue\((".*")\s*\)', script, re.S)
    if not m:
        return []
    try:
        payload = json.loads(json.loads(m.group(1)))
    except (ValueError, TypeError):
        return []
    refs = []
    for i, x in enumerate(payload[:-1]):
        if x == "variants" and isinstance(payload[i + 1], list):
            refs = payload[i + 1]
    def resolve_object(raw, seen=None):
        """Resolve one indexed object from Remix' streamed array.

        Numeric values in these objects are references into ``payload``.  We
        intentionally resolve only object fields (and nested object fields),
        because recursively dereferencing every integer also follows ordinary
        numeric product IDs and creates false cycles.
        """
        seen = set() if seen is None else seen
        if isinstance(raw, list):
            return [resolve_object(x, seen.copy()) for x in raw]
        if not isinstance(raw, dict):
            return raw
        resolved = {}
        for key_ref, value_ref in raw.items():
            try:
                key = payload[int(key_ref[1:])] if key_ref.startswith("_") else key_ref
            except (ValueError, IndexError, TypeError):
                key = key_ref
            if isinstance(value_ref, int) and 0 <= value_ref < len(payload) and value_ref not in seen:
                value = payload[value_ref]
                child_seen = seen | {value_ref}
            else:
                value, child_seen = value_ref, seen
            if isinstance(value, (dict, list)):
                value = resolve_object(value, child_seen)
            resolved[str(key)] = value
        return resolved

    out = []
    for pos, ref in enumerate(refs):
        try:
            raw = payload[ref]
            item = resolve_object(raw)
        except (IndexError, KeyError, TypeError, ValueError):
            continue
        stock = number(item.get("stock_quantity"), True)
        # Values are empirically only 0/1; retain raw value but avoid claiming unit count.
        weight = number(item.get("weight_value"))
        weight_unit = item.get("weight_unit")
        unit_label = item.get("unit_label")
        if unit_label == "gr" or weight_unit in ("gr", "g"):
            weight_grams = weight
        else:
            weight_grams = None
        item["_unit_conflict"] = bool(weight_unit == "kg" and unit_label == "gr")
        pricing = item.get("dynamic_price") if isinstance(item.get("dynamic_price"), dict) else {}
        price_info = item.get("price_info") if isinstance(item.get("price_info"), dict) else {}
        out.append({"id": str(item.get("id") or item.get("variant_id") or pos),
                    "description": tidy(str(item.get("name") or item.get("title") or "")),
                    "availability": "in_stock" if stock and stock > 0 else "out_of_stock" if stock == 0 else "unknown",
                    "stock_count": None, "stock_raw": str(item.get("stock_quantity")) if stock is not None else None,
                    "weight_grams": weight_grams, "weight_unit_raw": weight_unit,
                    "price_toman": number(item.get("final_price") or item.get("price"), True),
                    "wage_percent": number(item.get("wage") or price_info.get("wage_percent")),
                    "gold_price_toman": number(pricing.get("gold") or pricing.get("price"), True)
                    if pricing.get("name") == "gold" or pricing.get("type") == "gold" else None,
                    "attributes": item})
    return out


def eli_table_variants(soup):
    """Read Eli's branch inventory table with aligned weight, wage and price."""
    out = []
    table = soup.select_one("table.variations-table")
    if not table:
        return out
    for pos, row in enumerate(table.select("tr")):
        cells = [tidy(x.get_text(" ", strip=True)) for x in row.find_all(["th", "td"], recursive=False)]
        if len(cells) < 6 or cells[1] in {"", "وزن"}:
            continue
        weight = number(cells[1])
        wage = number(cells[2])
        prices = [number(x, True) for x in re.findall(r"[\d۰-۹][\d۰-۹,٬]*", cells[5])]
        prices = [x for x in prices if x and x > 0]
        if weight is None:
            continue
        # Discounted/current price is rendered last when both old and current
        # prices exist in the same table cell.
        current_price = prices[-1] if prices else None
        branch = cells[6] if len(cells) > 6 else ""
        out.append({"id": f"branch-row-{pos}-{weight}", "description": branch or cells[3],
                    "availability": "in_stock", "stock_count": None, "stock_raw": branch or None,
                    "weight_grams": weight, "weight_unit_raw": "gr", "price_toman": current_price,
                    "wage_percent": wage, "attributes": {"cells": cells, "branch": branch}})
    return out


def eli_text_variants(text):
    """Fallback for Eli's client-rendered branch table retained as visible text."""
    marker = "خرید وزن اجرت ویژگی متعلقات قیمت موجود در شعبه"
    if marker not in text:
        return []
    segment = text.split(marker, 1)[1].split("کد :", 1)[0]
    pattern = re.compile(
        r"([\d۰-۹]+(?:[.٫][\d۰-۹]+)?)\s+([\d۰-۹]+(?:[.٫][\d۰-۹]+)?)\s*%"
        r"(.{0,130}?)(?=(?:[\d۰-۹]+(?:[.٫][\d۰-۹]+)?)\s+[\d۰-۹]+(?:[.٫][\d۰-۹]+)?\s*%|$)"
    )
    out = []
    for pos, match in enumerate(pattern.finditer(segment)):
        weight, wage = number(match.group(1)), number(match.group(2))
        if weight is None or weight <= 0 or weight > 50:
            continue
        prices = [number(x, True) for x in re.findall(r"[\d۰-۹][\d۰-۹,٬]*\s*تومان", match.group(3))]
        prices = [x for x in prices if x and x > 0]
        out.append({"id": f"branch-text-row-{pos}-{weight}", "description": tidy(match.group(3)),
                    "availability": "in_stock", "stock_count": None, "stock_raw": None,
                    "weight_grams": weight, "weight_unit_raw": "gr",
                    "price_toman": prices[-1] if prices else None, "wage_percent": wage,
                    "attributes": {"row_text": tidy(match.group(0)), "parser": "visible_branch_table"}})
    return out


def woocommerce_variants(soup, *, price_divisor=1):
    """Read variant-local inventory, price and weight from WooCommerce."""
    form = soup.select_one("form.variations_form[data-product_variations]")
    if not form:
        return []
    raw = form.get("data-product_variations")
    if not raw or raw == "false":
        return []
    try:
        records = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(records, list):
        return []
    out = []
    for pos, item in enumerate(records):
        if not isinstance(item, dict):
            continue
        weight = number(item.get("weight"))
        price = number(item.get("display_price"), True)
        if price is not None and price_divisor != 1:
            price = int(round(price / price_divisor))
        in_stock = item.get("is_in_stock")
        purchasable = item.get("is_purchasable")
        prep = item.get("rjc_prep") if isinstance(item.get("rjc_prep"), dict) else {}
        prep_stock = number(prep.get("stock_qty"), True)
        ready = prep.get("source") == "stock" or bool(prep_stock and prep_stock > 0)
        if in_stock is False or purchasable is False:
            availability = "out_of_stock"
        elif ready or in_stock is True:
            availability = "in_stock"
        else:
            availability = "unknown"
        attrs = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
        description = " | ".join(f"{k}={v}" for k, v in attrs.items() if v)
        out.append({
            "id": str(item.get("variation_id") or f"woo-{pos}"),
            "description": tidy(description),
            "availability": availability,
            "stock_count": number(prep.get("stock_qty"), True),
            "stock_raw": item.get("availability_html") or prep.get("label"),
            "weight_grams": weight,
            "weight_unit_raw": "g" if weight is not None else None,
            "price_toman": price,
            "wage_percent": None,
            "attributes": item,
        })
    return out


def ora_initial_product(soup):
    """Decode only the public Next.js initialProduct prop, not related products."""
    for tag in soup.find_all("script"):
        source = tag.string or tag.get_text()
        if "initialProduct" not in source or "self.__next_f.push" not in source:
            continue
        match = re.search(r"push\((\[.*\])\)", source, re.S)
        if not match:
            continue
        try:
            payload = json.loads(match[1])[1]
            node = json.loads(payload.split(":", 1)[1])
        except (ValueError, IndexError, TypeError):
            continue

        def walk(value):
            if isinstance(value, dict):
                if isinstance(value.get("initialProduct"), dict):
                    return value["initialProduct"]
                for child in value.values():
                    found = walk(child)
                    if found:
                        return found
            elif isinstance(value, list):
                for child in value:
                    found = walk(child)
                    if found:
                        return found
            return None

        product = walk(node)
        if product:
            return product
    return None


def kia_initial_product(soup):
    """Decode Kia's public server-rendered product state."""
    for tag in soup.find_all("script"):
        source = tag.string or tag.get_text()
        if "window.__INITIAL_STATE__=" not in source:
            continue
        match = re.search(r"window\.__INITIAL_STATE__\s*=\s*", source)
        if not match:
            continue
        try:
            state_source = source[match.end():]
            product_key = re.search(r'^\{\s*"product"\s*:\s*', state_source)
            if not product_key:
                continue
            product_state, _ = json.JSONDecoder().raw_decode(state_source[product_key.end():])
        except (TypeError, ValueError):
            continue
        product = product_state.get("product") if isinstance(product_state, dict) else None
        if isinstance(product, dict):
            return product
    return None


def extract(site, url, body):
    soup = BeautifulSoup(body, "html.parser")
    heading = next((h for h in soup.find_all("h1") if tidy(h.get_text(" ", strip=True))), None)
    if heading is None and site == "eli":
        heading = soup.select_one("h2.product-title")
    name = tidy(heading.get_text(" ", strip=True)) if heading else ""
    if len(name) < 3:
        return None
    text = visible_text(soup)
    if len(text) < 200:
        return None
    product_ld, crumbs, ld_blocks = ld_data(soup)
    attrs = attr_pairs(soup)
    images = []
    for image in [meta(soup, "og:image"), product_ld.get("image")]:
        for u in image if isinstance(image, list) else [image]:
            if isinstance(u, str) and u.startswith("http"):
                images.append(u)
    images = list(dict.fromkeys(images))[:30]
    offer = product_ld.get("offers") or {}
    if isinstance(offer, list):
        offer = offer[0] if offer else {}
    if not isinstance(offer, dict):
        offer = {}
    offer_is_range = offer.get("@type") == "AggregateOffer" and offer.get("price") is None
    offer_price = offer.get("lowPrice") if offer_is_range else offer.get("price")
    offer_currency = offer.get("priceCurrency")
    if offer_price is None and isinstance(offer.get("priceSpecification"), list):
        spec = next((x for x in offer["priceSpecification"] if isinstance(x, dict) and x.get("price")), {})
        offer_price, offer_currency = spec.get("price"), spec.get("priceCurrency")
    direct_price = meta(soup, "product_price") or meta(soup, "product:price:amount")
    price = number(direct_price if direct_price is not None else offer_price, True)
    if direct_price is None and offer_currency == "IRR" and price is not None:
        price //= 10
    old_price = number(meta(soup, "product_old_price"), True)
    price_kind = ("minimum_variant" if offer_is_range and direct_price is None else "exact") if price and price > 0 else None
    if price == 0:
        price = None
    if old_price == 0:
        old_price = None
    product_id = meta(soup, "product_id") or meta(soup, "product:retailer_item_id") or product_ld.get("productID")
    if product_id is None and site in {"parasteh", "eli", "avanegare"} and soup.body:
        body_classes = " ".join(soup.body.get("class", []))
        post_id = re.search(r"\bpostid-(\d+)\b", body_classes)
        if post_id:
            product_id = post_id[1]
    sku = str(product_ld.get("sku") or "") or None
    availability = "unknown"
    availability_raw = meta(soup, "availability") or meta(soup, "product:availability") or offer.get("availability")
    if availability_raw:
        availability = "out_of_stock" if re.search(r"outofstock|out.of.stock|ناموجود", str(availability_raw), re.I) else "in_stock" if re.search(r"instock|in.stock|موجود", str(availability_raw), re.I) else "unknown"
    rating = None
    rating_count = None
    review_count = None
    opinion_count = None
    agg = product_ld.get("aggregateRating") or {}
    if isinstance(agg, dict):
        rating = number(agg.get("ratingValue"))
        rating_count = number(agg.get("ratingCount"), True)
        review_count = number(agg.get("reviewCount"), True)
    sold_count = None
    sold_kind = "missing"
    m = re.search(r"بیش از\s*([\d۰-۹,٬]+)\s*عدد\s*به\s*فروش\s*رسیده", text)
    if m:
        sold_count, sold_kind = number(m[1], True), "at_least"
    else:
        m = re.search(r"([\d۰-۹,٬]+)\s*(?:عدد\s*)?(?:فروش\s*رفته|فروخته\s*شده)", text)
        if m:
            sold_count, sold_kind = number(m[1], True), "exact"
    stock_count = match_num(text, r"فقط\s*([\d۰-۹,٬]+)\s*عدد\s*در\s*انبار")
    weight = match_num(text, r"(?:وزن(?:\s*طلا|\s*حدودی)?\s*[:：]?\s*~?\s*)([\d۰-۹.,٫]+)\s*(?:گرم|gr)\b", False)
    gold_price = match_num(text, r"(?:نرخ|قیمت)\s*(?:هر\s*)?گرم\s*طلای\s*(?:۱۸|18)\s*عیار\s*[:：]?\s*([\d۰-۹,٬]+)")
    if gold_price is None:
        gold_price = match_num(text, r"قیمت\s*(?:روز\s*)?طلا(?:ی)?(?:\s*(?:۱۸|18)\s*عیار)?\s*[:：]?\s*([\d۰-۹,٬]+)")
    # A page-wide wage match can belong to a related-product card.  Wages are
    # therefore populated only by product/variant-specific branches below.
    wage_pct = None
    if not crumbs and site in {"taj", "saatchi", "mio"}:
        crumb_nodes = soup.select(".breadcrumb a, .bread a")
        crumbs = [tidy(x.get_text(" ", strip=True)) for x in crumb_nodes if tidy(x.get_text(" ", strip=True))]
        crumbs = [x for x in crumbs if x not in {"خانه", "صفحه اصلی"}]
    # Breadcrumb schemas commonly append the current product as their last
    # item. It is evidence of location, not a product category.
    crumbs = [x for x in crumbs if tidy(x).casefold() != tidy(name).casefold()]
    category = crumbs[-1] if crumbs else None
    branches = []
    variants = []
    view_count = None
    product = None
    weight_kind = "selected" if weight else "missing"
    if site == "kia":
        product = kia_initial_product(soup)
        if product:
            product_id = product.get("id") or product_id
            sku = product.get("code") or sku
            gold_price = number(product.get("goldPrice"), True) or gold_price
            wage_pct = number(product.get("wage"))
            inventories = product.get("inventories") or []
            for pos, item in enumerate(inventories):
                if not isinstance(item, dict):
                    continue
                detail = item.get("priceDetail") if isinstance(item.get("priceDetail"), dict) else {}
                price_data = item.get("price") if isinstance(item.get("price"), dict) else {}
                variants.append({
                    "id": str(item.get("id") or f"inventory-{pos}"),
                    "description": tidy(" | ".join(str(x) for x in
                        [item.get("goldType"), item.get("size"), item.get("description")] if x)),
                    "availability": "in_stock",
                    "stock_count": None,
                    "stock_raw": "inventory_in_initial_state",
                    "weight_grams": number(item.get("weight")),
                    "weight_unit_raw": "g",
                    "price_toman": number(price_data.get("finalPrice") or detail.get("finalPrice"), True),
                    "wage_percent": wage_pct,
                    "gold_price_toman": number(detail.get("goldPrice"), True) or gold_price,
                    "attributes": item,
                })
            if variants:
                prices = [v["price_toman"] for v in variants if v["price_toman"]]
                price = min(prices) if prices else price
                price_kind = "exact" if len(variants) == 1 else "minimum_variant"
                availability, availability_raw = "in_stock", "initial_state.inventories"
                if len(variants) == 1:
                    weight, weight_kind = variants[0]["weight_grams"], "selected"
                else:
                    weight, weight_kind = None, "all_variants"
        own_wage = attrs.get("اجرت") or attrs.get("اجرت ساخت")
        if wage_pct is None:
            wage_pct = number(own_wage) if own_wage is not None else None
        # The nominal product weight is present in the product's own JSON-LD
        # description even when the visible page only shows an approximate price.
        if weight is None:
            description = str(product_ld.get("description") or "")
            weight = match_num(description, r"\bوزن\s*([\d۰-۹.,٫]+)\s*(?:گرم|gr)\b", False)
            if weight is not None:
                weight_kind = "nominal_jsonld_description"
        header = soup.select_one(".product-header")
        htext = tidy(header.get_text(" ", strip=True)) if header else text[:300]
        if "ناموجود" in htext[:200]:
            availability, availability_raw = "out_of_stock", "ناموجود"
        elif "موجود" in htext[:200]:
            availability, availability_raw = "in_stock", "موجود"
        m = re.search(r"کد محصول\s*[:：]\s*([^\s]+)", text)
        sku = sku or (m[1] if m else None)
        if "حدود قیمت" in text[:600] or "فعلاً موجود نیست" in text[:600]:
            price_kind = "estimated" if price else None
        if price is None:
            price = match_num(text, r"(?:حدود قیمت|قیمت نهایی)\s*~?\s*([\d۰-۹,٬]+)\s*تومان")
            if price: price_kind = "estimated" if "حدود قیمت" in text[:600] else "exact"
    elif site == "doris":
        variants = doris_variants(soup)
        if variants:
            availability = "in_stock" if any(v["availability"] == "in_stock" for v in variants) else "out_of_stock"
            availability_raw = "variant_stock_quantity_binary"
            prices = [v["price_toman"] for v in variants if v["price_toman"] and v["price_toman"] > 0]
            if prices:
                price, price_kind = min(prices), "minimum_variant"
            if len(variants) == 1:
                weight = variants[0]["weight_grams"]
                weight_kind = "selected" if weight is not None else "missing"
            else:
                weight = None
                weight_kind = "all_variants"
            branches = list(dict.fromkeys(v["attributes"].get("operator_fullname") for v in variants
                                          if v["availability"] == "in_stock" and v["attributes"].get("operator_fullname")))
            variant_gold = {v.get("gold_price_toman") for v in variants if v.get("gold_price_toman")}
            variant_wages = {v.get("wage_percent") for v in variants if v.get("wage_percent") is not None}
            if len(variant_gold) == 1:
                gold_price = variant_gold.pop()
            if len(variant_wages) == 1:
                wage_pct = variant_wages.pop()
    elif site == "parasteh":
        variants = woocommerce_variants(soup)
        if variants:
            ready = [v for v in variants if v["availability"] == "in_stock"]
            availability = "in_stock" if ready else "out_of_stock"
            availability_raw = "woocommerce_variant_inventory"
            prices = [v["price_toman"] for v in ready if v["price_toman"]]
            if prices:
                price = min(prices)
                price_kind = "exact" if len(ready) == 1 else "minimum_variant"
            if len(ready) == 1:
                weight, weight_kind = ready[0]["weight_grams"], "selected"
            else:
                weight, weight_kind = None, "all_variants"
        panel = soup.select_one(".pdp-comment-section")
        ptext = tidy(panel.get_text(" ", strip=True)) if panel else text
        m = re.search(r"امتیازدهی\s*([\d۰-۹.٫]+)\s*از\s*5\s*در\s*([\d۰-۹,٬]+)\s*امتیازدهی مشتری", ptext)
        if m:
            rating, rating_count = number(m[1]), number(m[2], True)
            review_count = match_num(ptext, r"\(\s*([\d۰-۹,٬]+)\s*بازخورد مشتری")
        if "اکنون موجود نیست" in text[:1500]:
            availability, availability_raw = "out_of_stock", "اکنون موجود نیست"
        elif "آماده ارسال" in text[:1000]:
            availability, availability_raw = "in_stock", "آماده ارسال"
        # Parasteh publishes both the market rate and its own discounted base
        # rate.  Product pricing uses the latter.
        site_base = match_num(text, r"قیمت\s*پرسته\s*[:：]\s*([\d۰-۹,٬]+)")
        if site_base:
            gold_price = site_base
    elif site == "taj":
        review_count = match_num(text, r"دیدگاه‌های کاربران درباره.{0,100}?([\d۰-۹,٬]+)\s*دیدگاه")
        if price is None:
            product_price_node = soup.select_one(".pr-price-row .price-con")
            price_text = tidy(product_price_node.get_text(" ", strip=True)) if product_price_node else ""
            match = re.search(r"(~?)\s*([\d۰-۹,٬]+)\s*تومان", price_text)
            if match:
                price, price_kind = number(match[2], True), "estimated" if match[1] else "exact"
        if "موجود شد خبرم کن" in text[:1800]:
            availability, availability_raw = "out_of_stock", "موجود شد خبرم کن"
    elif site == "saatchi":
        m = re.search(r"★\s*([\d۰-۹.٫]+)\s*امتیاز\s*([\d۰-۹,٬]+)\s*نظر\s*([\d۰-۹,٬]+)\s*دیدگاه", text)
        if m:
            rating, opinion_count, review_count = number(m[1]), number(m[2], True), number(m[3], True)
        product_id = product_id or meta(soup, "product_id")
        panel = soup.select_one(".price-template")
        panel_text = tidy(panel.get_text(" ", strip=True)) if panel else ""
        if price is None and panel_text:
            price = match_num(panel_text, r"قیمت\s*[:：]\s*([\d۰-۹,٬]+)")
            if price is not None:
                price_kind = "estimated" if "وزن حدودی" in panel_text or "سفارش ساخت" in panel_text else "exact"
        if panel_text and gold_price is None:
            gold_price = match_num(panel_text, r"نرخ طلای روز\s*[:：]\s*([\d۰-۹,٬]+)")
        if panel_text:
            wage_pct = match_num(panel_text, r"اجرت\s*[:：]\s*([\d۰-۹.,٫]+)\s*درصد", False)
    elif site == "mio":
        if "جهت اطلاع از موجود شدن وارد شوید" in text:
            availability, availability_raw = "out_of_stock", "جهت اطلاع از موجود شدن وارد شوید"
        m = re.search(r"موجود در شعب\s+(.{1,250}?)(?:دست ساز|رنگ طلا|مشخصات|$)", text)
        if m:
            branches = [tidy(x) for x in re.split(r"[,،]", m[1]) if tidy(x)]
            availability, availability_raw = "in_stock", "موجود در شعب"
        if price is None:
            match = re.search(re.escape(name) + r".{0,200}?([\d۰-۹,٬]+)\s*تومان", text)
            if match:
                price, price_kind = number(match[1], True), "exact"
    elif site == "eli":
        # Some products publish branch/weight rows; retain all rows in attributes.
        branches = list(dict.fromkeys(re.findall(r"شعبه\s*([^،,|\n]{2,50})", text)))[:20]
        form = soup.select_one("form[data-product_id]")
        if form:
            product_id = form.get("data-product_id") or product_id
        table_variants = eli_table_variants(soup) or eli_text_variants(text)
        if table_variants:
            variants = table_variants
            availability, availability_raw = "in_stock", "branch_inventory_table"
            weight, weight_kind = (table_variants[0]["weight_grams"], "selected") if len(table_variants) == 1 else (None, "all_variants")
            prices = [v["price_toman"] for v in table_variants if v["price_toman"]]
            if prices:
                price, price_kind = min(prices), "minimum_variant" if len(prices) > 1 else "exact"
            wages = [v["wage_percent"] for v in table_variants if v["wage_percent"] is not None]
            if wages and len(set(wages)) == 1:
                wage_pct = wages[0]
        weight_attr = attrs.get("وزن") or attrs.get("وزن:") or attrs.get("وزن：")
        if weight_attr and not variants:
            raw_weights = re.findall(r"[\d۰-۹]+(?:[.,٫][\d۰-۹]+)?", weight_attr)
            for i, raw_weight in enumerate(raw_weights):
                w = number(raw_weight)
                if w is None:
                    continue
                variants.append({"id": f"weight-option-{i}-{w}", "description": str(w),
                                 "availability": "unknown", "stock_count": None, "stock_raw": None,
                                 "weight_grams": w, "weight_unit_raw": None, "price_toman": None,
                                 "wage_percent": None, "attributes": {"weight_option_raw": raw_weight}})
            if variants:
                weight, weight_kind = None, "all_variants"
    elif site == "avanegare":
        # Avanegare emits WooCommerce prices in rials. Normalize each aligned
        # variation to toman while retaining its original object in attrs.
        variants = woocommerce_variants(soup, price_divisor=10)
        if variants:
            ready = [v for v in variants if v["availability"] == "in_stock"]
            availability = "in_stock" if ready else "out_of_stock"
            availability_raw = "woocommerce_variant_inventory"
            prices = [v["price_toman"] for v in ready if v["price_toman"]]
            if prices:
                price = min(prices)
                price_kind = "exact" if len(ready) == 1 else "minimum_variant"
            if len(ready) == 1:
                weight, weight_kind = ready[0]["weight_grams"], "selected"
            else:
                weight, weight_kind = None, "all_variants"
        m = re.search(r"امتیازدهی\s*([\d۰-۹.٫]+)\s*از\s*5\s*در\s*([\d۰-۹,٬]+)\s*امتیازدهی مشتری", text)
        if m:
            value, count = number(m[1]), number(m[2], True)
            # 0/5 with one rating is a template defect seen in the audit.
            if value and value > 0:
                rating, rating_count = value, count
        if "ناموجود" in text[:1500]:
            availability, availability_raw = "out_of_stock", "ناموجود"
        # The header rate is published in rials on Avanegare.
        rial_rate = match_num(text, r"هر\s*گرم\s*طلا\s*(?:۱۸|18)\s*عیار\s*[:：]\s*([\d۰-۹,٬]+)\s*ریال")
        if rial_rate:
            gold_price = rial_rate // 10
    elif site == "ora":
        product = ora_initial_product(soup)
        if product:
            product_id = product.get("_id") or product_id
            sku = product.get("sku") or sku
            price = number(product.get("price"), True)
            price_kind = "exact" if price is not None else None
            stock_count = number(product.get("stock"), True)
            availability = "in_stock" if stock_count and stock_count > 0 else "out_of_stock" if stock_count == 0 else "unknown"
            availability_raw = "initialProduct.stock"
            rating = number(product.get("averageRating"))
            review_count = number(product.get("reviewCount"), True)
            if rating == 0:
                rating = None
            rating_count = review_count if rating is not None else None
            sold_count = number(product.get("totalSold"), True)
            sold_kind = "exact" if sold_count is not None else "missing"
            view_count = number(product.get("viewCount"), True)
            cats = [x.get("name") for x in product.get("categories", []) if isinstance(x, dict) and x.get("name")]
            if cats:
                category, crumbs = cats[0], cats
            wage_pct = number(product.get("wages"))
            pricing = product.get("pricing") or {}
            gold_price = number(pricing.get("effectiveGoldPrice"), True)
            images = list(dict.fromkeys(images + [urljoin("https://oragallery.com", x["url"])
                                                    for x in product.get("images", []) if isinstance(x, dict) and x.get("url")]))[:30]
            weights = product.get("weights") or []
            if len(weights) == 1:
                weight = number(weights[0].get("weight"))
                weight_kind = "selected"
            else:
                weight = None
                weight_kind = "all_variants" if weights else "missing"
            options = pricing.get("options") or []
            for i, option in enumerate(weights):
                w = number(option.get("weight"))
                count = number(option.get("stock"), True)
                matching = next((x for x in options if number(x.get("weight")) == w and x.get("size", "") == option.get("size", "")), {})
                variants.append({"id": str(option.get("_id") or f"weight-{i}-{w}-{option.get('size','')}"),
                                 "description": tidy(str(option.get("size") or w or i)),
                                 "availability": "in_stock" if count and count > 0 else "out_of_stock" if count == 0 else "unknown",
                                 "stock_count": count, "stock_raw": str(option.get("stock")) if count is not None else None,
                                 "weight_grams": w, "weight_unit_raw": "gr", "price_toman": number(matching.get("total"), True),
                                 "wage_percent": wage_pct, "attributes": option})
            attrs.update({"productCode": product.get("productCode"), "createdAt": product.get("createdAt"),
                          "updatedAt": product.get("updatedAt"), "isFeatured": product.get("isFeatured")})
    payment_options = [x for x in ["اسنپ پی", "دیجی پی", "تارا", "وام", "اقساط"] if x in text[:2500]]
    raw = {"meta": {k: meta(soup, k) for k in ["product_id", "product_name", "product_price", "product_old_price", "availability", "product:price:amount", "product:availability"] if meta(soup, k) is not None},
           "jsonld_product": product_ld, "attributes": attrs, "text_excerpt": text[:12000]}
    if product and site == "ora":
        raw["ora_initial_product"] = product
        raw["view_count_self_visit_estimate"] = 1
    elif product and site == "kia":
        raw["kia_initial_product"] = product
    material = None
    if site == "avanegare":
        has_gold, has_silver = "طلا" in name, "نقره" in name
        material = "gold_and_silver" if has_gold and has_silver else "gold" if has_gold else "silver" if has_silver else None
    if site == "mio" and availability == "out_of_stock" and price and gold_price \
            and abs(price / gold_price - 1) <= 0.01:
        # On unavailable Mio pages the global per-gram gold rate may be emitted
        # as product-price metadata. Do not store it as a final product price.
        price, price_kind = None, None
    # Definite inventory means a ready item or at least one ready variant.
    # A made-to-order item is supply, but it is not on-hand inventory.  Generic
    # notification-modal text is ignored by bounding checks to the product area.
    product_area = re.split(r"محصولات مشابه|محصولات پیشنهادی|پرسش و پاسخ", text, maxsplit=1)[0]
    notify_phrases = ("موجود شد خبرم کن", "جهت اطلاع از موجود شدن وارد شوید", "در صورت موجود شدن اطلاع")
    has_notify_action = any(x in product_area for x in notify_phrases)
    has_made_to_order = "سفارش ساخت" in product_area
    has_ready_item = "موجود در انبار" in product_area or "آماده ارسال" in product_area
    if site == "saatchi":
        # Related products are rendered before the main detail block on some
        # Saatchi pages. Only statuses attached to this product's variant
        # controls can establish ready inventory.
        variant_statuses = [tidy(x.get_text(" ", strip=True))
                            for x in soup.select(".variant-wrapper .variant-option .availability-status")]
        if variant_statuses:
            has_made_to_order = any("سفارش ساخت" in x for x in variant_statuses)
            has_ready_item = any("موجود" in x and "ناموجود" not in x for x in variant_statuses)
    if has_notify_action:
        availability, availability_raw = "out_of_stock", "notify_when_available_action"
    elif has_made_to_order and not has_ready_item:
        availability, availability_raw = "made_to_order", "made_to_order_without_ready_variant"
    return {"name": name, "site_product_id": str(product_id) if product_id else None,
            "sku": sku, "availability": availability, "availability_raw": availability_raw,
            "price_toman": price, "price_kind": price_kind, "old_price_toman": old_price,
            "gold_price_toman": gold_price, "weight_grams": weight, "weight_kind": weight_kind,
            "wage_percent": wage_pct, "wage_toman": None, "karat": "18" if "۱۸ عیار" in text[:1500] or "18 عیار" in text[:1500] else None,
            "material": material, "sold_count": sold_count, "sold_count_kind": sold_kind,
            "stock_count": stock_count, "rating_value": rating, "rating_count": rating_count,
            "review_count": review_count, "opinion_count": opinion_count,
            "favorite_count": None, "view_count": view_count,
            "category_raw": category, "category_path": crumbs,
            "attributes": attrs, "images": images, "branches": branches,
            "payment_options": payment_options, "raw_metrics": raw,
            "variants": variants, "reviews": parsed_reviews(soup, site)}
