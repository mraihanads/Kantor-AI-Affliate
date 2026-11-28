"""Automated tests for Phase B Kelompok 4: Products & History Page, Search/Filter, Detail Dialog, and Safe Operations."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer, QUrl
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from app_gui import create_main_window
from database.db import ProductDatabase, ProductRecord
from gui.dialogs.product_detail_dialog import ProductDetailDialog
from services.collector_service import ProductFilterCriteria
from tests.test_stage3_product_collector import _MockOfferCard, _MockProductOfferPage


def _get_qapp() -> QApplication:
    inst = QApplication.instance()
    if isinstance(inst, QApplication):
        return inst
    return QApplication([])


def _pump_until(app: QApplication, predicate: Any, timeout_ms: int = 6000) -> bool:
    if predicate():
        return True
    loop = QEventLoop()
    timer = QTimer()
    timer.setInterval(20)

    def _check() -> None:
        if predicate():
            timer.stop()
            loop.quit()

    timer.timeout.connect(_check)
    QTimer.singleShot(timeout_ms, loop.quit)
    timer.start()
    loop.exec()
    timer.stop()
    app.processEvents()
    return bool(predicate())


def _write_png(path: Path, width: int = 400, height: int = 400) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(QColor("#16A34A"))
    assert image.save(str(path), "PNG") is True
    return path


def _seed_local_session(window: Any, tmp_path: Path) -> None:
    seed_file = tmp_path / "seed_state.json"
    seed_file.write_text(
        json.dumps(
            {
                "cookies": [
                    {"name": "sid", "value": "val", "domain": ".shopee.co.id", "path": "/"}
                ],
                "origins": [],
            }
        ),
        encoding="utf-8",
    )
    window.session_service.import_storage_state(seed_file)


def test_products_page_init_empty_state_and_dashboard_navigation(tmp_path: Path) -> None:
    """Verify page initialization, empty database state, navigation from Dashboard, and theme toggle."""
    app = _get_qapp()
    window = create_main_window(user_data_dir=tmp_path / "ProductsEmptyData")
    window.show()
    app.processEvents()

    # Dashboard 'Lihat Semua Produk' button navigates to 'products'
    window.dashboard_page.view_all_btn.click()
    app.processEvents()
    assert window.current_page_key == "products"

    page = window.products_page
    assert page.products_table.rowCount() == 0
    assert page.products_table.isVisible() is False
    assert page.empty_state_frame.isVisible() is True
    assert "Belum Ada Produk" in page.empty_title_label.text()
    assert page.detail_btn.isEnabled() is False
    assert page.copy_link_btn.isEnabled() is False
    assert page.open_link_btn.isEnabled() is False
    assert page.open_screenshot_btn.isEnabled() is False

    # Empty state CTA navigates directly to Product Collector page
    page.empty_action_btn.click()
    app.processEvents()
    assert window.current_page_key == "collector"

    # Theme toggle Dark -> Light -> Dark propagates cleanly
    window.navigate_to("products")
    window.toggle_theme()
    assert window.theme_manager.mode == "light"
    window.toggle_theme()
    assert window.theme_manager.mode == "dark"

    window.close()


def test_database_and_service_query_search_filter_and_pagination(tmp_path: Path) -> None:
    """Verify parameterized SQLite queries, wildcard escaping, distinct options, source URL, and pagination."""
    window = create_main_window(user_data_dir=tmp_path / "ServiceQueryData")
    db = ProductDatabase(window.config_service.get_config().db_path)

    for idx in range(1, 31):
        kw = "sepatu lari" if idx <= 18 else "tas kerja"
        has_link = idx % 2 == 1
        col_st = "collected" if idx <= 25 else "deselected"
        lk_st = (
            "verified"
            if has_link and col_st == "collected"
            else ("cancelled" if col_st == "deselected" else "unavailable")
        )
        db.insert_product(
            ProductRecord(
                keyword=kw,
                product_title=f"Produk Diskon 50% Seri_{idx:02d}",
                product_id=f"shopee:99:{1000 + idx}",
                affiliate_link=f"https://s.shopee.co.id/itemLink{idx:03d}" if has_link and col_st == "collected" else "",
                collection_status=col_st,
                link_status=lk_st,
            ),
            source_url=f"https://shopee.co.id/product/99/{1000 + idx}",
        )

    svc = window.collector_service
    opts = svc.get_product_filter_options()
    assert opts["keywords"] == ["sepatu lari", "tas kerja"]
    assert "collected" in opts["collection_statuses"]
    assert "deselected" in opts["collection_statuses"]

    # Pagination check (page_size=15 -> 2 pages of 15)
    p1 = svc.query_products_page(ProductFilterCriteria(page=1, page_size=15))
    p2 = svc.query_products_page(ProductFilterCriteria(page=2, page_size=15))
    assert p1.total_in_db == 30
    assert p1.total_matching == 30
    assert p1.total_pages == 2
    assert len(p1.records) == 15
    assert len(p2.records) == 15
    assert p1.records[0].id != p2.records[0].id

    # LIKE wildcard escaping check ('50%' and 'Seri_05' must match literally, not all rows)
    exact_search = svc.query_products_page(
        ProductFilterCriteria(search_query="50% Seri_05")
    )
    assert exact_search.total_matching == 1
    assert exact_search.records[0].product_title == "Produk Diskon 50% Seri_05"

    # Stored source_url retrieval from product_dedup_keys without schema bloat
    rec_detail, src_url = svc.get_product_detail(exact_search.records[0].id or 0)
    assert rec_detail is not None
    assert src_url == "https://shopee.co.id/product/99/1005"

    window.close()


def test_products_page_table_search_filters_clear_refresh_and_pagination(
    tmp_path: Path,
) -> None:
    """Verify table population, search (title/ID/keyword), status filters, has-link filter, clear, and refresh."""
    app = _get_qapp()
    user_dir = tmp_path / "ProductsFilterData"
    window = create_main_window(user_data_dir=user_dir)
    db = ProductDatabase(window.config_service.get_config().db_path)

    valid_shot = _write_png(user_dir / "output" / "screenshots" / "sepatu" / "p1.png")

    db.insert_product(
        ProductRecord(
            keyword="sepatu pria",
            product_title="Sepatu Running Ultraboost Hitam",
            product_id="shopee:101:5001",
            affiliate_link="https://s.shopee.co.id/runBoost5001",
            screenshot_path="output/screenshots/sepatu/p1.png",
            collection_status="collected",
            link_status="verified",
            collected_at="2026-11-27 20:00:00",
        ),
        source_url="https://shopee.co.id/product/101/5001",
    )
    db.insert_product(
        ProductRecord(
            keyword="tas wanita",
            product_title="Tas Selempang Kulit Sintetis",
            product_id="shopee:202:6002",
            affiliate_link="https://s.shopee.co.id/tasManual6002",
            screenshot_path="output/screenshots/tas/missing_file.png",
            collection_status="collected",
            link_status="manual_verified",
            collected_at="2026-11-27 20:05:00",
        )
    )
    db.insert_product(
        ProductRecord(
            keyword="jaket pria",
            product_title="Jaket Bomber Parasut Waterproof",
            product_id="shopee:303:7003",
            affiliate_link="",
            screenshot_path="",
            collection_status="collected",
            link_status="unavailable",
            collected_at="2026-11-27 20:10:00",
        )
    )
    db.insert_product(
        ProductRecord(
            keyword="sepatu pria",
            product_title="Sepatu Pantofel Kantor",
            product_id="shopee:101:5009",
            affiliate_link="",
            screenshot_path="",
            collection_status="deselected",
            link_status="cancelled",
            collected_at="2026-11-27 20:15:00",
        )
    )
    assert valid_shot.exists()

    window.show()
    window.navigate_to("products")
    page = window.products_page

    # Wait for non-blocking thumbnail batch decoding
    assert _pump_until(
        app,
        lambda: page._pending_thumb_row >= len(page.current_records),
        timeout_ms=3000,
    )

    assert page.products_table.isVisible() is True
    assert page.empty_state_frame.isVisible() is False
    assert page.products_table.rowCount() == 4
    assert "Total: 4 produk" in page.count_badge.text()

    # Check screenshot status column: newest first -> row 3 is Ultraboost ('saved'), row 2 is Tas ('missing'), row 1 is Jaket ('N/A')
    assert page.products_table.item(3, 1).text() == "Sepatu Running Ultraboost Hitam"
    assert page.products_table.item(3, 7).text() == "saved"
    assert not page.products_table.item(3, 0).icon().isNull()
    assert page.products_table.item(2, 7).text() == "missing"
    assert page.products_table.item(2, 0).text() == "No Img"
    assert page.products_table.item(1, 7).text() == "N/A"
    assert "Ultraboost" in page.products_table.item(3, 1).toolTip()

    # 1. Search by Product Title
    page.search_input.setText("Ultraboost")
    page.apply_filters_now()
    assert page.products_table.rowCount() == 1
    assert page.current_records[0].product_title == "Sepatu Running Ultraboost Hitam"

    # 2. Search by Product ID
    page.search_input.setText("202:6002")
    page.apply_filters_now()
    assert page.products_table.rowCount() == 1
    assert page.current_records[0].product_title == "Tas Selempang Kulit Sintetis"

    # 3. Search by Keyword
    page.search_input.setText("jaket pria")
    page.apply_filters_now()
    assert page.products_table.rowCount() == 1
    assert page.current_records[0].product_title == "Jaket Bomber Parasut Waterproof"

    # 4. Clear filters restores all 4 rows
    page.clear_filters_btn.click()
    app.processEvents()
    assert page.products_table.rowCount() == 4

    # 5. Filter by Collection Status ('deselected')
    idx_deselected = page.collection_status_combo.findData("deselected")
    assert idx_deselected >= 0
    page.collection_status_combo.setCurrentIndex(idx_deselected)
    app.processEvents()
    assert page.products_table.rowCount() == 1
    assert page.current_records[0].product_title == "Sepatu Pantofel Kantor"

    # 6. Filter by Link Status ('manual_verified') after clearing
    page.clear_filters()
    idx_manual = page.link_status_combo.findData("manual_verified")
    assert idx_manual >= 0
    page.link_status_combo.setCurrentIndex(idx_manual)
    app.processEvents()
    assert page.products_table.rowCount() == 1
    assert page.current_records[0].product_title == "Tas Selempang Kulit Sintetis"

    # 7. Filter by 'Hanya yang memiliki Affiliate Link'
    page.clear_filters()
    page.has_link_checkbox.setChecked(True)
    app.processEvents()
    assert page.products_table.rowCount() == 2

    # 8. Unmatched search shows filtered empty state & 'Reset Filter' recovers all rows
    page.search_input.setText("kata_kunci_tidak_ada_sama_sekali")
    page.apply_filters_now()
    assert page.products_table.isVisible() is False
    assert page.empty_state_frame.isVisible() is True
    assert "Tidak Ada Produk yang Cocok" in page.empty_title_label.text()
    page.empty_action_btn.click()
    app.processEvents()
    assert page.products_table.rowCount() == 4

    window.close()


def test_product_detail_dialog_copy_open_missing_and_invalid_link_handling(
    tmp_path: Path,
) -> None:
    """Verify ProductDetailDialog, Copy Link, Open Link, Open Screenshot, missing files, and invalid URL protection."""
    app = _get_qapp()
    user_dir = tmp_path / "DetailAndActionsData"
    window = create_main_window(user_data_dir=user_dir)
    db = ProductDatabase(window.config_service.get_config().db_path)

    shot_file = _write_png(user_dir / "output" / "screenshots" / "jam" / "jam_1.png")
    opened_urls: list[QUrl] = []

    def _mock_opener(qurl: QUrl) -> bool:
        opened_urls.append(qurl)
        return True

    window.products_page._url_opener = _mock_opener

    # Row 1: Complete valid product with screenshot & source_url
    db.insert_product(
        ProductRecord(
            keyword="jam tangan",
            product_title="Jam Tangan Digital Waterproof",
            product_id="shopee:77:9001",
            affiliate_link="https://s.shopee.co.id/jamValid9001",
            screenshot_path="output/screenshots/jam/jam_1.png",
            collection_status="collected",
            link_status="verified",
            collected_at="2026-11-27 21:30:00",
        ),
        source_url="https://shopee.co.id/product/77/9001",
    )

    # Row 2: Product missing affiliate link & missing screenshot
    db.insert_product(
        ProductRecord(
            keyword="jam tangan",
            product_title="Jam Tangan Tanpa Link",
            product_id="",
            affiliate_link="",
            screenshot_path="",
            collection_status="collected",
            link_status="unavailable",
        )
    )

    # Row 3: Legacy/corrupt row with invalid non-Shopee HTTP link
    bad_id = db.insert_product(
        ProductRecord(
            keyword="jam tangan",
            product_title="Jam Tangan URL Rusak",
            affiliate_link="",
            collection_status="collected",
            link_status="unavailable",
        )
    )
    db.update_product(
        bad_id,
        affiliate_link="http://untrusted.example.com/phishing",
        link_status="verified",
    )

    window.show()
    window.navigate_to("products")
    page = window.products_page
    app.processEvents()
    assert page.products_table.rowCount() == 3

    # --- A. Row 0 (newest = bad URL): Copy & Open MUST be disabled and blocked! ---
    page.products_table.selectRow(0)
    app.processEvents()
    assert page.selected_record() is not None
    assert page.selected_record().product_title == "Jam Tangan URL Rusak"
    assert page.copy_link_btn.isEnabled() is False
    assert page.open_link_btn.isEnabled() is False
    assert page.copy_selected_affiliate_link() is False
    assert page.open_selected_affiliate_link() is False
    assert opened_urls == []

    bad_dlg = page.open_selected_product_detail()
    assert isinstance(bad_dlg, ProductDetailDialog)
    assert bad_dlg.copy_link_btn.isEnabled() is False
    assert bad_dlg.open_link_btn.isEnabled() is False
    assert bad_dlg.copy_affiliate_link() is False
    assert bad_dlg.open_affiliate_link() is False
    assert bad_dlg.feedback_label.isVisible() is True
    bad_dlg.close()

    # --- B. Row 1 (missing link & missing screenshot): N/A fallbacks & safe disabled actions ---
    page.products_table.selectRow(1)
    app.processEvents()
    assert page.copy_link_btn.isEnabled() is False
    assert page.open_link_btn.isEnabled() is False
    assert page.open_screenshot_btn.isEnabled() is False
    assert page.open_selected_screenshot() is False

    missing_dlg = page.open_selected_product_detail()
    assert missing_dlg is not None
    assert missing_dlg.field_value_labels["product_id"].text() == "N/A"
    assert missing_dlg.field_value_labels["source_url"].text() == "N/A"
    assert missing_dlg.field_value_labels["affiliate_link"].text() == "N/A"
    assert missing_dlg.field_value_labels["screenshot_path"].text() == "N/A"
    assert missing_dlg.thumb_label.text() == "No\nPreview"
    assert missing_dlg.open_screenshot_file() is False
    missing_dlg.close()

    # --- C. Row 2 (valid complete product): Copy Link, Open Link, Open Screenshot, Double Click Detail ---
    page.products_table.selectRow(2)
    app.processEvents()
    assert page.copy_link_btn.isEnabled() is True
    assert page.open_link_btn.isEnabled() is True
    assert page.open_screenshot_btn.isEnabled() is True

    assert page.copy_selected_affiliate_link() is True
    assert QApplication.clipboard().text() == "https://s.shopee.co.id/jamValid9001"

    assert page.open_selected_affiliate_link() is True
    assert len(opened_urls) == 1
    assert opened_urls[0].toString() == "https://s.shopee.co.id/jamValid9001"

    assert page.open_selected_screenshot() is True
    assert len(opened_urls) == 2
    assert opened_urls[1].isLocalFile() is True
    assert Path(opened_urls[1].toLocalFile()).resolve() == shot_file.resolve()

    # Double-clicking row 2 opens ProductDetailDialog with large thumbnail & stored source URL
    page._on_table_row_double_clicked(2, 1)
    app.processEvents()
    good_dlg = page.active_detail_dialog
    assert good_dlg is not None
    assert good_dlg.title_label.text() == "Jam Tangan Digital Waterproof"
    assert good_dlg.field_value_labels["source_url"].text() == "https://shopee.co.id/product/77/9001"
    assert good_dlg.thumb_label.pixmap() is not None
    assert not good_dlg.thumb_label.pixmap().isNull()

    # Detail dialog buttons also work cleanly
    QApplication.clipboard().clear()
    assert good_dlg.copy_affiliate_link() is True
    assert QApplication.clipboard().text() == "https://s.shopee.co.id/jamValid9001"
    assert good_dlg.open_affiliate_link() is True
    assert good_dlg.open_screenshot_file() is True
    assert len(opened_urls) == 4

    good_dlg.close_btn.click()
    app.processEvents()
    window.close()


def test_end_to_end_collector_review_gate_auto_refreshes_products_page(
    tmp_path: Path,
) -> None:
    """Regression & integration test: Collector -> Review Gate -> auto-populates Products & History Page."""
    app = _get_qapp()
    window = create_main_window(user_data_dir=tmp_path / "E2EGroup1To4Data")
    _seed_local_session(window, tmp_path)
    window.show()
    app.processEvents()

    class _MockBrowserSession:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def __enter__(self) -> "_MockBrowserSession":
            return self

        def __exit__(self, *_a: Any, **_kw: Any) -> None:
            return None

        def verify_shopee_offer_access(self) -> _MockProductOfferPage:
            return _MockProductOfferPage(
                cards=[
                    _MockOfferCard(
                        "Ransel Laptop Waterproof",
                        shop_id=88,
                        item_id=4101,
                        short_link="https://s.shopee.co.id/ranselLink4101",
                    ),
                    _MockOfferCard(
                        "Ransel Sekolah Kanvas",
                        shop_id=88,
                        item_id=4102,
                        short_link="https://s.shopee.co.id/ranselLink4102",
                    ),
                ]
            )

    window.collector_service._browser_session_cls = _MockBrowserSession  # type: ignore[assignment]

    window.navigate_to("collector")
    c_page = window.collector_page
    c_page.keyword_input.setText("ransel")
    c_page.target_spin.setValue(2)
    assert c_page.start_collection() is True

    # Approve at Group 3 Review Gate
    assert _pump_until(app, lambda: c_page.active_review_dialog is not None, timeout_ms=6000)
    assert c_page.active_review_dialog is not None
    c_page.active_review_dialog.approve_btn.click()

    assert _pump_until(
        app,
        lambda: c_page.state_badge.text() == "Completed" and not c_page.is_collecting,
        timeout_ms=6000,
    )

    # Switch to Group 4 Products & History Page -> newly collected items are immediately visible
    window.navigate_to("products")
    p_page = window.products_page
    assert _pump_until(
        app,
        lambda: p_page._pending_thumb_row >= len(p_page.current_records),
        timeout_ms=3000,
    )
    assert p_page.products_table.rowCount() == 2
    titles = {rec.product_title for rec in p_page.current_records}
    assert titles == {"Ransel Laptop Waterproof", "Ransel Sekolah Kanvas"}

    window.close()
