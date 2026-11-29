"""Automated tests for Phase B Kelompok 3: ProductReviewDialog, Review Gate, and ManualAffiliateLinkDialog."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication
from shiboken6 import Shiboken

from app_gui import create_main_window
from collector.affiliate_link_collector import AffiliateLinkCollector
from collector.product_normalizer import CollectedProductItem
from database.db import ProductDatabase, ProductRecord
from gui.dialogs.manual_affiliate_link_dialog import ManualAffiliateLinkDialog
from gui.dialogs.product_review_dialog import ProductReviewDialog
from services.collector_service import ManualLinkPromptPayload, get_item_selection_key
from tests.test_stage3_product_collector import _MockOfferCard, _MockProductOfferPage


def _get_qapp() -> QApplication:
    inst = QApplication.instance()
    if isinstance(inst, QApplication):
        return inst
    return QApplication([])


def _pump_until(app: QApplication, predicate: Any, timeout_ms: int = 6000) -> bool:
    """Non-blocking Qt event loop waiter for QThread & non-blocking modal dialog tests."""
    if predicate():
        return True

    loop = QEventLoop()
    check_timer = QTimer()
    check_timer.setInterval(20)

    def _check() -> None:
        if predicate():
            check_timer.stop()
            loop.quit()

    check_timer.timeout.connect(_check)
    QTimer.singleShot(timeout_ms, loop.quit)
    check_timer.start()
    loop.exec()
    check_timer.stop()
    app.processEvents()
    return bool(predicate())


def _write_sample_png(path: Path, width: int = 600, height: int = 600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = QImage(width, height, QImage.Format.Format_ARGB32)
    img.fill(QColor("#5CE67E"))
    assert img.save(str(path), "PNG") is True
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


def test_product_review_dialog_selection_bulk_actions_thumbnails_and_large_batch(
    tmp_path: Path,
) -> None:
    """Verify ProductReviewDialog init, thumbnails, fallback, stable keys, Select/Deselect All, empty guard, Approve, and Cancel."""
    app = _get_qapp()
    valid_png = _write_sample_png(tmp_path / "screenshots" / "prod_1.png")

    items = [
        CollectedProductItem(
            keyword="sepatu",
            product_title="Sepatu Lari Pria Pro",
            product_id="shop1_item101",
            source_url="https://shopee.co.id/product/1/101",
            screenshot_path=str(valid_png),
            screenshot_status="saved",
            link_status="pending",
            collected_at="2026-11-27 21:00:00",
            db_id=101,
        ),
        CollectedProductItem(
            keyword="sepatu",
            product_title="Sepatu Sneakers Kasual",
            product_id="shop1_item102",
            source_url="https://shopee.co.id/product/1/102",
            screenshot_path=str(tmp_path / "screenshots" / "missing_file.png"),
            screenshot_status="failed",
            link_status="pending",
            collected_at="2026-11-27 21:00:05",
            db_id=102,
        ),
        CollectedProductItem(
            keyword="sepatu",
            product_title="Sepatu Slip On Ringan",
            product_id="shop1_item103",
            source_url="https://shopee.co.id/product/1/103",
            screenshot_path="",
            screenshot_status="failed",
            link_status="pending",
            collected_at="2026-11-27 21:00:10",
            db_id=103,
        ),
    ]

    approved_payloads: list[list[str]] = []
    cancelled_count = 0

    dialog = ProductReviewDialog(
        items=items,
        screenshot_resolver=lambda raw: Path(raw) if raw and Path(raw).exists() else None,
        theme_mode="dark",
    )
    dialog.review_approved.connect(lambda keys: approved_payloads.append(list(keys)))
    dialog.review_cancelled.connect(lambda: None)

    dialog.show()
    # Allow progressive thumbnail batches to complete via event loop
    assert _pump_until(
        app,
        lambda: dialog._pending_thumb_index >= dialog.total_collected,
        timeout_ms=2000,
    )

    # 1. Verify initial state & counters
    assert dialog.total_collected == 3
    assert dialog.selected_count == 3
    assert dialog.collected_count_label.text() == "Collected: 3"
    assert dialog.selected_count_label.text() == "Selected: 3 / 3"
    assert dialog.approve_btn.isEnabled() is True
    assert dialog.selection_hint_label.isVisible() is False

    # 2. Verify valid scaled thumbnail vs graceful fallback on missing screenshot
    row_1 = dialog._rows_by_key["db:101"]
    row_2 = dialog._rows_by_key["db:102"]
    assert row_1.thumb_label.pixmap() is not None
    assert not row_1.thumb_label.pixmap().isNull()
    assert row_1.thumb_label.pixmap().width() <= 72
    assert row_2.thumb_label.text() == "No\nPreview"

    # 3. Individual deselection by stable identity key (NOT list index)
    dialog.set_item_selected("db:102", False)
    assert dialog.selected_count == 2
    assert dialog.selected_keys() == ["db:101", "db:103"]
    assert dialog.selected_count_label.text() == "Selected: 2 / 3"

    # 4. Deselect All -> empty selection state disables Approve Selected and blocks submission
    dialog.deselect_all_btn.click()
    app.processEvents()
    assert dialog.selected_count == 0
    assert dialog.selected_keys() == []
    assert dialog.approve_btn.isEnabled() is False
    assert dialog.selection_hint_label.isVisible() is True

    # Calling _on_approve_clicked directly when 0 selected MUST NOT emit or close
    dialog._on_approve_clicked()
    assert approved_payloads == []
    assert dialog.isVisible() is True

    # 5. Select All -> restores all 3 items cleanly, then uncheck db:103 and Approve
    dialog.select_all_btn.click()
    app.processEvents()
    assert dialog.selected_count == 3
    assert dialog.approve_btn.isEnabled() is True

    dialog.set_item_selected("db:103", False)
    dialog.set_theme_mode("light")
    dialog.approve_btn.click()
    app.processEvents()

    assert approved_payloads == [["db:101", "db:102"]]

    # 6. Cancel Review & large batch (40 items) responsiveness check
    large_items = [
        CollectedProductItem(
            keyword="tas",
            product_title=f"Tas Selempang Wanita Model #{i}",
            product_id=f"p_{i}",
            screenshot_path=str(valid_png) if i % 4 == 0 else "",
            screenshot_status="saved" if i % 4 == 0 else "failed",
            db_id=500 + i,
        )
        for i in range(1, 41)
    ]
    cancel_dialog = ProductReviewDialog(items=large_items, theme_mode="dark")

    def _on_cancelled() -> None:
        nonlocal cancelled_count
        cancelled_count += 1

    cancel_dialog.review_cancelled.connect(_on_cancelled)
    cancel_dialog.show()
    assert _pump_until(
        app,
        lambda: cancel_dialog._pending_thumb_index >= 40,
        timeout_ms=3000,
    )
    assert cancel_dialog.total_collected == 40
    assert cancel_dialog.selected_count == 40

    cancel_dialog.cancel_btn.click()
    cancel_dialog.close()
    app.processEvents()
    # Must emit review_cancelled exactly once (never duplicate on closeEvent)
    assert cancelled_count == 1


def test_review_gate_partial_approval_processes_only_selected_products(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify Review Gate pauses scraping, approves ONLY checked items, and never touches unselected items."""
    app = _get_qapp()
    window = create_main_window(user_data_dir=tmp_path / "ReviewApproveData")
    _seed_local_session(window, tmp_path)
    window.show()
    window.navigate_to("collector")
    app.processEvents()

    cards = [
        _MockOfferCard(
            "Aksesoris Alpha Pilihan",
            shop_id=10,
            item_id=1001,
            short_link="https://s.shopee.co.id/alphaLink1001",
        ),
        _MockOfferCard(
            "Aksesoris Beta Dilewati",
            shop_id=10,
            item_id=1002,
            short_link="https://s.shopee.co.id/betaLink1002",
        ),
        _MockOfferCard(
            "Aksesoris Gamma Pilihan",
            shop_id=10,
            item_id=1003,
            short_link="https://s.shopee.co.id/gammaLink1003",
        ),
    ]
    mock_offer_page = _MockProductOfferPage(cards=cards)

    link_calls_titles: list[str] = []
    orig_collect_link = AffiliateLinkCollector.collect_link_for_product

    def _spy_collect_link(self_lc: Any, page: Any, cards_locator: Any, item: CollectedProductItem) -> Any:
        link_calls_titles.append(item.product_title)
        return orig_collect_link(self_lc, page=page, cards_locator=cards_locator, item=item)

    monkeypatch.setattr(AffiliateLinkCollector, "collect_link_for_product", _spy_collect_link)

    class _MockBrowserSession:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            self.closed = False

        def __enter__(self) -> "_MockBrowserSession":
            return self

        def __exit__(self, *_a: Any, **_kw: Any) -> None:
            self.closed = True

        def verify_shopee_offer_access(self) -> _MockProductOfferPage:
            return mock_offer_page

    sessions: list[_MockBrowserSession] = []

    def _factory(*a: Any, **kw: Any) -> _MockBrowserSession:
        inst = _MockBrowserSession(*a, **kw)
        sessions.append(inst)
        return inst

    window.collector_service._browser_session_cls = _factory  # type: ignore[assignment]

    page = window.collector_page
    page.keyword_input.setText("aksesoris")
    page.target_spin.setValue(3)
    assert page.start_collection() is True

    # 1. Wait until worker reaches Review Gate and opens ProductReviewDialog
    assert _pump_until(
        app,
        lambda: page.active_review_dialog is not None
        and page.state_badge.text() == "Waiting Review",
        timeout_ms=8000,
    )
    # No affiliate links may have been requested BEFORE admin approves review!
    assert link_calls_titles == []
    assert sessions[0].closed is False

    review_dlg = page.active_review_dialog
    assert review_dlg is not None
    assert review_dlg.total_collected == 3

    # Find stable key for "Aksesoris Beta Dilewati" and uncheck it
    beta_key = next(
        key
        for key, row in review_dlg._rows_by_key.items()
        if "Beta" in row.item.product_title
    )
    review_dlg.set_item_selected(beta_key, False)
    assert review_dlg.selected_count == 2

    # 2. Approve selected items (Alpha + Gamma only)
    review_dlg.approve_btn.click()

    assert _pump_until(
        app,
        lambda: page.state_badge.text() == "Completed" and not page.is_collecting,
        timeout_ms=8000,
    )
    assert sessions[0].closed is True
    assert page.active_review_dialog is None
    assert page._worker is None
    assert page._worker_thread is None

    # 3. Verify AffiliateLinkCollector was NEVER called for unselected product Beta
    assert link_calls_titles == ["Aksesoris Alpha Pilihan", "Aksesoris Gamma Pilihan"]
    assert "Aksesoris Beta Dilewati" not in link_calls_titles

    # 4. Verify SQLite database records reflect exact selection & deselection
    stored = window.collector_service.list_products(keyword="aksesoris")
    by_title = {rec.product_title: rec for rec in stored}
    assert by_title["Aksesoris Alpha Pilihan"].affiliate_link == "https://s.shopee.co.id/alphaLink1001"
    assert by_title["Aksesoris Alpha Pilihan"].link_status == "verified"
    assert by_title["Aksesoris Gamma Pilihan"].affiliate_link == "https://s.shopee.co.id/gammaLink1003"
    assert by_title["Aksesoris Gamma Pilihan"].link_status == "verified"

    beta_rec = by_title["Aksesoris Beta Dilewati"]
    assert beta_rec.affiliate_link == ""
    assert beta_rec.collection_status == "deselected"
    assert beta_rec.link_status == "cancelled"
    assert beta_rec.sheets_status == "skipped"

    # Unselected product must NOT appear in pending Google sync queue
    unsynced_titles = [r.product_title for r in window.collector_service._db.list_unsynced_products()]
    assert "Aksesoris Beta Dilewati" not in unsynced_titles
    assert "2 disetujui" in page.summary_body_label.text()
    assert "1 dilewati" in page.summary_body_label.text()

    window.close()


def test_review_gate_rejected_and_external_cancel_while_waiting_at_review(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify rejecting Review Gate AND clicking Cancel while at Review Gate exit cleanly with zero deadlocks."""
    app = _get_qapp()
    window = create_main_window(user_data_dir=tmp_path / "ReviewRejectCancelData")
    _seed_local_session(window, tmp_path)
    window.show()
    window.navigate_to("collector")
    app.processEvents()

    link_attempts: list[str] = []
    monkeypatch.setattr(
        AffiliateLinkCollector,
        "collect_link_for_product",
        lambda *_a, **_kw: link_attempts.append("called"),
    )

    created_sessions: list[Any] = []

    class _MockBrowserSession:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            self.closed = False
            created_sessions.append(self)

        def __enter__(self) -> "_MockBrowserSession":
            return self

        def __exit__(self, *_a: Any, **_kw: Any) -> None:
            self.closed = True

        def verify_shopee_offer_access(self) -> _MockProductOfferPage:
            return _MockProductOfferPage(
                cards=[
                    _MockOfferCard(
                        "Kemeja Flanel Pria",
                        shop_id=22,
                        item_id=3001,
                        short_link="https://s.shopee.co.id/flanel3001",
                    )
                ]
            )

    window.collector_service._browser_session_cls = _MockBrowserSession  # type: ignore[assignment]
    page = window.collector_page

    # --- Scenario A: Admin clicks Cancel Review inside ProductReviewDialog ---
    page.keyword_input.setText("kemeja")
    page.target_spin.setValue(1)
    assert page.start_collection() is True
    assert _pump_until(app, lambda: page.active_review_dialog is not None, timeout_ms=5000)

    assert page.active_review_dialog is not None
    page.active_review_dialog.cancel_btn.click()

    assert _pump_until(
        app,
        lambda: page.state_badge.text() == "Cancelled" and not page.is_collecting,
        timeout_ms=5000,
    )
    assert link_attempts == []
    assert created_sessions[0].closed is True
    assert page.active_review_dialog is None
    assert page._worker is None
    assert page._worker_thread is None
    assert "Cancelled by Admin" in page.summary_body_label.text()

    # --- Scenario B: Admin clicks CollectorPage's Cancel button while Review Dialog is open ---
    # Because cancelled items had their dedup keys removed, collecting "kemeja" again works cleanly!
    page.keyword_input.setText("kemeja")
    page.target_spin.setValue(1)
    assert page.start_collection() is True
    assert _pump_until(app, lambda: page.active_review_dialog is not None, timeout_ms=5000)

    open_dlg = page.active_review_dialog
    assert open_dlg is not None and open_dlg.isVisible() is True

    # Trigger cooperative cancel from the main page while review gate is waiting
    page.cancel_btn.click()

    assert _pump_until(
        app,
        lambda: page.state_badge.text() == "Cancelled" and not page.is_collecting,
        timeout_ms=5000,
    )
    assert link_attempts == []
    assert created_sessions[1].closed is True
    assert page.active_review_dialog is None
    assert (not Shiboken.isValid(open_dlg)) or (open_dlg.isVisible() is False)
    assert page._worker is None
    assert page._worker_thread is None
    assert page.start_btn.isEnabled() is True

    window.close()


def test_manual_affiliate_link_dialog_validation_clipboard_and_worker_flow(
    tmp_path: Path,
) -> None:
    """Verify ManualAffiliateLinkDialog strict validation, Copy Link clipboard, duplicate check, Confirm, and Cancel in Worker."""
    app = _get_qapp()

    # 1. Standalone dialog validation + duplicate link check + Copy Link test
    db = ProductDatabase(tmp_path / "manual_unit.db")
    existing_id = db.insert_product(
        ProductRecord(
            keyword="sepatu",
            product_title="Produk Lama",
            affiliate_link="https://s.shopee.co.id/alreadyTaken99",
            status="collected",
            collection_status="collected",
            link_status="verified",
        )
    )
    assert existing_id > 0

    thumb_path = _write_sample_png(tmp_path / "manual_thumb.png", 300, 300)
    window = create_main_window(user_data_dir=tmp_path / "ManualFlowData")
    _seed_local_session(window, tmp_path)

    # Seed an existing product in window's DB to test duplicate short-link rejection
    window.collector_service._db.insert_product(
        ProductRecord(
            keyword="awal",
            product_title="Produk Sudah Punya Link",
            affiliate_link="https://s.shopee.co.id/dupLink777",
            status="collected",
            collection_status="collected",
            link_status="verified",
        )
    )

    confirmed_links: list[str] = []
    manual_dlg = ManualAffiliateLinkDialog(
        payload=ManualLinkPromptPayload(
            index=1,
            total=2,
            product_title="Jam Tangan Pria Chronograph",
            reason_message="Tombol Salin Tautan tidak menampilkan short link.",
            db_id=None,
            screenshot_path=str(thumb_path),
            link_status="unavailable",
        ),
        validator_fn=window.collector_service.validate_manual_link_candidate,
        screenshot_resolver=lambda p: Path(p) if Path(p).exists() else None,
        theme_mode="dark",
    )
    manual_dlg.link_confirmed.connect(confirmed_links.append)
    manual_dlg.show()
    app.processEvents()

    # Initially Copy Link is disabled and empty Confirm MUST NOT succeed
    assert manual_dlg.copy_btn.isEnabled() is False
    manual_dlg.confirm_btn.click()
    app.processEvents()
    assert confirmed_links == []
    assert manual_dlg.isVisible() is True
    assert manual_dlg.feedback_label.isVisible() is True

    # Invalid URL (non-HTTPS or wrong domain) keeps Copy Link disabled and blocks Confirm
    manual_dlg.link_input.setText("http://example.com/bukan-shopee")
    app.processEvents()
    assert manual_dlg.copy_btn.isEnabled() is False
    manual_dlg.confirm_btn.click()
    app.processEvents()
    assert confirmed_links == []
    assert manual_dlg.isVisible() is True

    # Duplicate short link already assigned in DB is rejected
    manual_dlg.link_input.setText("https://s.shopee.co.id/dupLink777")
    app.processEvents()
    assert manual_dlg.copy_btn.isEnabled() is False
    assert "sudah terasosiasi" in manual_dlg.feedback_label.text()
    manual_dlg.confirm_btn.click()
    app.processEvents()
    assert confirmed_links == []

    # Valid Shopee Affiliate short link enables Copy Link & copies to clipboard
    valid_url = "https://s.shopee.co.id/manualValid888"
    manual_dlg.link_input.setText(valid_url)
    app.processEvents()
    assert manual_dlg.copy_btn.isEnabled() is True
    assert manual_dlg.copy_validated_link() is True
    assert QApplication.clipboard().text() == valid_url

    # Confirm emits validated URL and closes dialog
    manual_dlg.confirm_btn.click()
    app.processEvents()
    assert confirmed_links == [valid_url]

    # 2. End-to-End Worker Integration: Card 1 needs Manual Confirm, Card 2 needs Manual Cancel
    window.show()
    window.navigate_to("collector")
    app.processEvents()

    cards_without_auto_link = [
        _MockOfferCard(
            "Dompet Kulit Asli",
            shop_id=55,
            item_id=801,
            short_link="",  # Triggers manual affiliate link dialog!
        ),
        _MockOfferCard(
            "Dompet Kartu Formal",
            shop_id=55,
            item_id=802,
            short_link="",  # Triggers manual affiliate link dialog -> will Cancel!
        ),
    ]

    class _MockBrowserSession:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def __enter__(self) -> "_MockBrowserSession":
            return self

        def __exit__(self, *_a: Any, **_kw: Any) -> None:
            return None

        def verify_shopee_offer_access(self) -> _MockProductOfferPage:
            return _MockProductOfferPage(cards=cards_without_auto_link)

    window.collector_service._browser_session_cls = _MockBrowserSession  # type: ignore[assignment]
    page = window.collector_page
    page.keyword_input.setText("dompet")
    page.target_spin.setValue(2)
    assert page.start_collection() is True

    # Approve both products at Review Gate
    assert _pump_until(app, lambda: page.active_review_dialog is not None, timeout_ms=5000)
    assert page.active_review_dialog is not None
    assert get_item_selection_key(page.active_review_dialog._items[0]).startswith("db:")
    page.active_review_dialog.approve_btn.click()

    # Product 1/2 opens ManualAffiliateLinkDialog -> enter valid short link & Confirm
    assert _pump_until(
        app,
        lambda: page.active_manual_link_dialog is not None
        and page.state_badge.text() == "Manual Input",
        timeout_ms=5000,
    )
    dlg_1 = page.active_manual_link_dialog
    assert dlg_1 is not None
    assert "Dompet Kulit Asli" in dlg_1.product_title_label.text()
    dlg_1.link_input.setText("https://s.shopee.co.id/dompetManual801")
    app.processEvents()
    dlg_1.confirm_btn.click()

    # Product 2/2 opens ManualAffiliateLinkDialog -> click Cancel to skip cleanly
    assert _pump_until(
        app,
        lambda: page.active_manual_link_dialog is not None
        and "Dompet Kartu Formal" in page.active_manual_link_dialog.product_title_label.text(),
        timeout_ms=6000,
    )
    dlg_2 = page.active_manual_link_dialog
    assert dlg_2 is not None
    dlg_2.cancel_btn.click()

    # Collection completes cleanly with 1 verified manual link and 1 unavailable link
    assert _pump_until(
        app,
        lambda: page.state_badge.text() == "Completed" and not page.is_collecting,
        timeout_ms=6000,
    )

    dompet_records = window.collector_service.list_products(keyword="dompet")
    rec_map = {r.product_title: r for r in dompet_records}
    assert rec_map["Dompet Kulit Asli"].affiliate_link == "https://s.shopee.co.id/dompetManual801"
    assert rec_map["Dompet Kulit Asli"].link_status == "manual_verified"
    assert rec_map["Dompet Kartu Formal"].affiliate_link == ""
    assert rec_map["Dompet Kartu Formal"].link_status != "verified"

    window.close()
