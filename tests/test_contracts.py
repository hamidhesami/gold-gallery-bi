from pathlib import Path

from dashboard.build_gallery_bi_report import corrected_availability, weight_bin


ROOT = Path(__file__).resolve().parents[1]


def test_weight_band_boundaries_are_stable():
    expected = {
        0.0: 9, 0.0001: 0, 0.2499: 0, 0.25: 1, 0.5: 2, 0.75: 3,
        1.0: 4, 1.5: 5, 2.0: 6, 3.0: 7, 5.0: 8,
    }
    for value, band in expected.items():
        assert weight_bin(value) == band
    assert weight_bin(None) == 9


def test_made_to_order_is_not_ready_stock():
    raw = '{"text_excerpt":"این محصول فقط سفارش ساخت دارد"}'
    status, evidence = corrected_availability(raw, "in_stock", "raw")
    assert status == "made_to_order"
    assert evidence == "made_to_order_without_ready_variant"


def test_ready_variant_keeps_in_stock():
    raw = '{"text_excerpt":"سفارش ساخت؛ موجود در انبار"}'
    status, _ = corrected_availability(raw, "in_stock", "raw")
    assert status == "in_stock"


def test_notification_action_means_out_of_stock():
    raw = '{"text_excerpt":"موجود شد خبرم کن"}'
    status, _ = corrected_availability(raw, "in_stock", "raw")
    assert status == "out_of_stock"


def test_fixed_taxonomy_and_dashboard_are_present():
    categories = (ROOT / "config" / "product_type_order_v2.csv").read_text(encoding="utf-8")
    assert "product_type" in categories and "unknown" in categories
    html = (ROOT / "outputs" / "gallery_bi_v2" / "gallery_comparison_report.html").read_text(encoding="utf-8")
    assert "محصولات سفارش ساخت" in html
    assert "repeat(2,minmax(0,1fr))" in html


def test_all_gallery_entrypoints_exist():
    expected = {"avanegare", "doris", "eli", "kia", "mio", "ora", "parasteh", "saatchi", "taj"}
    found = {p.stem.removeprefix("crawl_") for p in (ROOT / "crawlers").glob("crawl_*.py")}
    assert expected <= found
