# راهنمای اجرا و نگهداری

تمام فرمان‌ها از ریشه مخزن اجرا می‌شوند.

## ۱. آماده‌سازی

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
playwright install chromium
```

برای حالت مرورگری هماتیت، وابستگی‌های `requirements-hematite.txt` نیز لازم است.

## ۲. کنترل وضعیت موجود

```bash
python3 scripts/gallery_crawl_status.py
python3 scripts/gallery_crawl_status.py --all-runs
```

پیش از شروع run تازه بررسی کنید اجرای ناقص قبلی وجود نداشته باشد. اجرای عادی همان run ناقص را ادامه می‌دهد؛ `--new-run` پنجره تاریخی تازه می‌سازد.

## ۳. اجرای کرولرها

همه گالری‌های هسته مشترک:

```bash
python3 -m gold_gallery_crawler.core all
```

یک گالری:

```bash
python3 -m gold_gallery_crawler.core kia
# یا
python3 crawlers/crawl_kia.py
```

گزینه‌های رایج:

```bash
python3 crawlers/crawl_kia.py --limit 50
python3 crawlers/crawl_kia.py --workers 3
python3 crawlers/crawl_kia.py --new-run
python3 crawlers/crawl_kia.py --skip-api
python3 crawlers/crawl_kia.py --out-dir /path/to/databases
```

`--limit` برای smoke test است. `--new-run` را برای حل یک خطای ساده روی run ناقص بی‌دلیل استفاده نکنید؛ ادامه همان run پوشش آن snapshot را کامل می‌کند. برای یک سایت دو فرایند هم‌زمان اجرا نکنید.

هماتیت:

```bash
python3 crawlers/hematite_crawler.py crawl --mode http
python3 crawlers/hematite_crawler.py crawl --mode http --limit 50
python3 crawlers/hematite_crawler.py report
```

برای گزینه‌های قطعی نسخه موجود:

```bash
python3 crawlers/hematite_crawler.py --help
python3 crawlers/hematite_crawler.py crawl --help
```

## ۴. تکمیل‌های هدفمند

بنا بر منبع و مجوز robots:

```bash
python3 scripts/import_wc_store.py eli
python3 scripts/import_wc_store.py parasteh
python3 scripts/refresh_pricing_gaps.py SITE --workers 3
python3 scripts/backfill_reviews.py taj
python3 scripts/reconcile_product_ids.py SITE
python3 scripts/repair_product_categories.py SITE
```

این ابزارها کاربرد خاص دارند. قبل از اجرا سند [`history/GALLERY_CRAWLERS_README_FA.md`](history/GALLERY_CRAWLERS_README_FA.md) و help همان فرمان را بخوانید.

## ۵. ساخت و ممیزی گزارش

```bash
python3 dashboard/build_gallery_bi_report.py
python3 scripts/persist_weight_evidence.py
python3 scripts/persist_pricing_evidence.py
python3 scripts/validate_pricing_handoff.py
```

خروجی اصلی:

- `outputs/gallery_bi_v2/gallery_comparison_report.html`
- `outputs/gallery_bi_v2/report_data.json`
- `outputs/gallery_bi_v2/product_classification.csv`
- `outputs/gallery_bi_v2/weight_coverage_by_availability.csv`
- خروجی‌های ممیزی قیمت و ناهنجاری‌های وزن در همان پوشه.

توجه: سازنده گزارش در ثابت `RUNS` یک run مشخص برای هر گالری انتخاب می‌کند. پس از کرول تازه، ابتدا کامل بودن run و پوشش آن را کنترل و سپس baseline را آگاهانه به‌روز کنید.

## ۶. اجرای داشبورد

```bash
python3 dashboard/gallery_bi_server.py --port 8765
```

نشانی: <http://127.0.0.1:8765/>

کنترل سلامت:

```bash
curl http://127.0.0.1:8765/health
```

دکمه «به‌روزرسانی از دیتابیس مرجع» کرولرها را اجرا نمی‌کند؛ `build_gallery_bi_report.py` و ممیزی وزن را روی دیتابیس‌های فعلی اجرا می‌کند. سرور باید در ترمینال باز بماند. برای استفاده دائمی باید سرویس محلی یا استقرار جدا طراحی شود.

## ۷. کنترل تحویل

پس از تغییر parser:

1. compile یا اجرای آزمایشی محدود؛
2. بررسی یک نمونه مثبت و یک نمونه‌ای که نباید match شود؛
3. کنترل `crawl_discovery` و پوشش run؛
4. بازسازی گزارش؛
5. مقایسه پوشش قبل/بعد؛
6. بررسی بصری هیت‌مپ، صفرها، خانه‌های مفقود و متن RTL.

پس از تغییر دسته یا قرارداد:

1. حفظ ترتیب همه ردیف‌ها؛
2. کنترل مجموع خانه‌ها با مخرج scope؛
3. کنترل سهم‌های درصدی نزدیک ۱۰۰٪ در مخرج تعریف‌شده؛
4. کنترل `unknown` و اقلام جداشده؛
5. ثبت نسخه و علت تغییر در مستندات.

## ۸. خطاهای متداول

- صفحه باز نمی‌شود: سرور فرایند ماندگار نیست یا پورت اشغال شده است؛ `/health` را بررسی کنید.
- دیتابیس تازه در گزارش دیده نمی‌شود: `RUNS` هنوز run قبلی را انتخاب کرده است.
- صفر زیاد دیده می‌شود: ابتدا پوشش و scope منبع را بررسی کنید؛ صفر را جای `NULL` نگذارید.
- وزن نامعلوم زیاد است: منبع ممکن است وزن ناموجودها را منتشر نکند؛ محصولات پیشنهادی را به محصول اصلی نسبت ندهید.
- پریمیوم بسیار بزرگ است: هم‌ترازی قیمت/وزن/نرخ و هزینه اجزای غیرطلایی را بررسی کنید؛ مقدار را خودکار cap نکنید.
