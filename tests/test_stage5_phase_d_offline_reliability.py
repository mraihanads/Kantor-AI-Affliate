"""Offline reliability tests for Fase D Group 3 Step 3.

Strictly offline/mocked (zero Shopee access, zero browser launch, zero real session,
zero Google Sync, zero production data access). Verifies:
1. Simulated `VerificationGateError` (at offer access, mid-Phase-1, and mid-Phase-2).
2. Immediate collector & browser session halt without retry or bypass.
3. Persistent file & GUI live-log `[ERROR]` recording with secret redaction.
4. Cooperative cancellation & worker/QThread cleanup without hanging threads.
5. SQLite database consistency (zero stuck `pending` links or unreviewed items in sync queue).
6. Honest GUI error/status presentation and control restoration.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from app_gui import create_main_window
from collector.affiliate_link_collector import AffiliateLinkCollector
from collector.product_normalizer import CollectedProductItem
from tests.test_stage3_product_collector import _MockOfferCard, _MockProductOfferPage
from utils.exceptions import VerificationGateError


def _get_qapp() -> QApplication:
    inst = QApplication.instance()
    return inst if isinstance(inst, QApplication) else QApplication([])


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


def _seed_dummy_offline_session(window: Any, tmp_path: Path) -> None:
    dummy = tmp_path / "offline_dummy_state.json"
    dummy.write_text(
        json.dumps(
            {
                "cookies": [
                    {"name": "mock_sid", "value": "MOCK_ONLY_1", "domain": ".shopee.co.id", "path": "/"}
                ],
                "origins": [],
            }
        ),
        encoding="utf-8",
    )
    window.session_service.import_storage_state(dummy)


def test_verification_gate_halt_at_search_logs_error_updates_gui_and_leaves_zero_hanging_workers(
    tmp_path: Path,
) -> None:
    """Simulate Step 2's exact VerificationGateError during search: verify halt, file/GUI log, DB=0, and QThread cleanup."""
    app = _get_qapp()
    baseline_threads = {t.ident for t in threading.enumerate()}

    iso_dir = tmp_path / "OfflineGateSearch"
    window = create_main_window(user_data_dir=iso_dir)
    _seed_dummy_offline_session(window, tmp_path)
    window.show()
    window.navigate_to("collector")
    app.processEvents()

    sessions_created: list[Any] = []

    class _CaptchaOnSearchPage(_MockProductOfferPage):
        def locator(self, selector: str) -> Any:
            if "captcha" in selector.lower():
                class _Hit:
                    def count(self) -> int:
                        return 1
                return _Hit()
            return super().locator(selector)

    class _MockSession:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            self.entered = 0
            self.closed = False
            sessions_created.append(self)

        def __enter__(self) -> "_MockSession":
            self.entered += 1
            return self

        def __exit__(self, *_a: Any, **_kw: Any) -> None:
            self.closed = True

        def verify_shopee_offer_access(self) -> _CaptchaOnSearchPage:
            return _CaptchaOnSearchPage(cards=[])

    window.collector_service._browser_session_cls = _MockSession  # type: ignore[assignment]
    page = window.collector_page
    page.keyword_input.setText("jam tangan")
    page.target_spin.setValue(1)

    assert page.start_collection() is True
    assert _pump_until(
        app,
        lambda: not page.is_collecting and page.state_badge.text() == "Failed",
        timeout_ms=6000,
    )

    # 1. Browser session opened exactly once (no retry) and closed cleanly
    assert len(sessions_created) == 1
    assert sessions_created[0].entered == 1
    assert sessions_created[0].closed is True

    # 2. Worker & QThread fully cleaned up (zero hanging worker/thread)
    assert page._worker is None
    assert page._worker_thread is None
    assert window.collector_service.is_running is False
    active_extra_threads = [
        t for t in threading.enumerate()
        if t.ident not in baseline_threads and "Dummy" not in t.name
    ]
    assert active_extra_threads == []

    # 3. GUI error/status presentation is accurate and controls are restored
    assert page.state_badge.text() == "Failed"
    assert page.progress_bar.format() == "Terhenti"
    assert page.summary_title_label.text() == "Keterangan Kendala"
    assert "CAPTCHA" in page.summary_body_label.text() or "verifikasi" in page.summary_body_label.text().lower()
    assert page.start_btn.isEnabled() is True
    assert page.cancel_btn.isEnabled() is False

    # 4. File log AND GUI live log explicitly record [ERROR] stop-condition without secrets
    cfg = window.config_service.get_config()
    disk_log = cfg.log_file.read_text(encoding="utf-8")
    assert "[ERROR]" in disk_log
    assert "tanpa bypass" in disk_log.lower()
    assert "MOCK_ONLY_1" not in disk_log
    assert "tanpa bypass" in page.log_view.toPlainText().lower()

    # 5. Database has 0 products & 0 unsynced items
    assert window.collector_service._db.count_products() == 0
    assert window.collector_service._db.list_unsynced_products() == []

    window.close()
    app.processEvents()


def test_db_consistency_when_verification_gate_interrupts_mid_phase1_or_mid_phase2(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ensure mid-run VerificationGateError never leaves unreviewed items in sync queue or stuck 'pending' link_status."""
    app = _get_qapp()
    iso_dir = tmp_path / "OfflineGateMidRun"
    window = create_main_window(user_data_dir=iso_dir)
    _seed_dummy_offline_session(window, tmp_path)
    window.show()
    window.navigate_to("collector")
    app.processEvents()

    db = window.collector_service._db

    # --- PART A: VerificationGateError mid-Phase-1 AFTER Card 1 was already inserted into SQLite ---
    cards_p1 = [
        _MockOfferCard("Botol Minum Olahraga Alpha", shop_id=10, item_id=901, short_link="https://s.shopee.co.id/botolAlpha901"),
        _MockOfferCard("Botol Minum Olahraga Beta", shop_id=10, item_id=902, short_link="https://s.shopee.co.id/botolBeta902"),
    ]
    offer_page_p1 = _MockProductOfferPage(cards=cards_p1)

    orig_extract = window.collector_service
    from collector.product_collector import ProductCollector
    real_extract = ProductCollector._extract_product_details_from_card
    extract_calls = {"n": 0}

    def _bomb_on_second_card(self_pc: Any, card: Any) -> tuple[str, str, str]:
        extract_calls["n"] += 1
        if extract_calls["n"] == 2:
            raise VerificationGateError(
                "Proteksi verifikasi platform (CAPTCHA / OTP / Security Check) terdeteksi. Proses dihentikan tanpa bypass."
            )
        return real_extract(self_pc, card)

    monkeypatch.setattr(ProductCollector, "_extract_product_details_from_card", _bomb_on_second_card)

    class _SessionP1:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            self.closed = False

        def __enter__(self) -> "_SessionP1":
            return self

        def __exit__(self, *_a: Any, **_kw: Any) -> None:
            self.closed = True

        def verify_shopee_offer_access(self) -> _MockProductOfferPage:
            return offer_page_p1

    s1_holder: list[_SessionP1] = []

    def _make_s1(*a: Any, **kw: Any) -> _SessionP1:
        inst = _SessionP1(*a, **kw)
        s1_holder.append(inst)
        return inst

    window.collector_service._browser_session_cls = _make_s1  # type: ignore[assignment]
    page = window.collector_page
    page.keyword_input.setText("botol")
    page.target_spin.setValue(2)
    assert page.start_collection() is True

    assert _pump_until(app, lambda: not page.is_collecting and page.state_badge.text() == "Failed", timeout_ms=6000)
    assert s1_holder[0].closed is True

    # Card 1 was NEVER reviewed by admin -> MUST be marked cancelled/skipped and excluded from Google Sync queue!
    rows_p1 = db.list_products(keyword="botol")
    assert len(rows_p1) == 1
    assert rows_p1[0].collection_status == "cancelled"
    assert rows_p1[0].link_status == "cancelled"
    assert rows_p1[0].drive_status == "skipped"
    assert rows_p1[0].sheets_status == "skipped"
    assert db.list_unsynced_products() == []
    # Dedup keys must also be released so the user can collect 'Botol Minum Olahraga Alpha' later!
    assert db.is_duplicate("Botol Minum Olahraga Alpha", keyword="botol", product_identifier="shopee:10:901") is False

    # Restore normal card extraction for Part B
    monkeypatch.setattr(ProductCollector, "_extract_product_details_from_card", real_extract)

    # --- PART B: VerificationGateError mid-Phase-2 AFTER Review Gate Approval (Card 1 verified, Card 2 hits CAPTCHA) ---
    cards_p2 = [
        _MockOfferCard("Ransel Kerja Pria Satu", shop_id=20, item_id=911, short_link="https://s.shopee.co.id/ranselSatu911"),
        _MockOfferCard("Ransel Kerja Pria Dua", shop_id=20, item_id=912, short_link="https://s.shopee.co.id/ranselDua912"),
    ]
    offer_page_p2 = _MockProductOfferPage(cards=cards_p2)

    real_collect_link = AffiliateLinkCollector.collect_link_for_product
    link_calls = {"n": 0}

    def _captcha_on_second_link(self_lc: Any, page: Any, cards_locator: Any, item: CollectedProductItem) -> Any:
        link_calls["n"] += 1
        if link_calls["n"] == 2:
            raise VerificationGateError(
                "Proteksi verifikasi platform (CAPTCHA / OTP / Security Check) terdeteksi saat membuat link."
            )
        return real_collect_link(self_lc, page=page, cards_locator=cards_locator, item=item)

    monkeypatch.setattr(AffiliateLinkCollector, "collect_link_for_product", _captcha_on_second_link)

    class _SessionP2:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            self.closed = False

        def __enter__(self) -> "_SessionP2":
            return self

        def __exit__(self, *_a: Any, **_kw: Any) -> None:
            self.closed = True

        def verify_shopee_offer_access(self) -> _MockProductOfferPage:
            return offer_page_p2

    s2_holder: list[_SessionP2] = []
    window.collector_service._browser_session_cls = lambda *a, **kw: (s2_holder.append(_SessionP2(*a, **kw)) or s2_holder[-1])  # type: ignore[assignment]

    page.keyword_input.setText("ransel")
    page.target_spin.setValue(2)
    assert page.start_collection() is True

    # Approve both at Review Gate
    assert _pump_until(app, lambda: page.active_review_dialog is not None, timeout_ms=6000)
    assert page.active_review_dialog is not None
    page.active_review_dialog.approve_btn.click()

    assert _pump_until(app, lambda: not page.is_collecting and page.state_badge.text() == "Failed", timeout_ms=6000)
    assert s2_holder[0].closed is True
    assert page._worker is None
    assert page._worker_thread is None

    rows_p2 = {r.product_title: r for r in db.list_products(keyword="ransel")}
    assert rows_p2["Ransel Kerja Pria Satu"].affiliate_link == "https://s.shopee.co.id/ranselSatu911"
    assert rows_p2["Ransel Kerja Pria Satu"].link_status == "verified"
    # Second item MUST NOT stay stuck on link_status='pending' after run halted!
    assert rows_p2["Ransel Kerja Pria Dua"].affiliate_link == ""
    assert rows_p2["Ransel Kerja Pria Dua"].link_status == "unavailable"

    # ProductsPage was notified via collection_data_updated even on failure (without needing manual navigation/refresh)
    assert len(window.products_page.current_records) == 3  # 1 cancelled botol + 2 ransel
    assert "3 produk" in window.products_page.count_badge.text()

    window.close()
    app.processEvents()


def test_cancel_during_manual_link_gate_and_window_shutdown_cleanup(
    tmp_path: Path,
) -> None:
    """Verify cooperative cancellation while blocked on ManualAffiliateLinkDialog leaves consistent DB and zero hanging threads."""
    app = _get_qapp()
    iso_dir = tmp_path / "OfflineCancelManualGate"
    window = create_main_window(user_data_dir=iso_dir)
    _seed_dummy_offline_session(window, tmp_path)
    window.show()
    window.navigate_to("collector")
    app.processEvents()

    cards = [
        _MockOfferCard("Kemeja Linen Pria", shop_id=30, item_id=951, short_link=""),  # empty short_link -> opens Manual Link Dialog
    ]

    class _SessionM:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            self.closed = False

        def __enter__(self) -> "_SessionM":
            return self

        def __exit__(self, *_a: Any, **_kw: Any) -> None:
            self.closed = True

        def verify_shopee_offer_access(self) -> _MockProductOfferPage:
            return _MockProductOfferPage(cards=cards)

    holders: list[_SessionM] = []
    window.collector_service._browser_session_cls = lambda *a, **kw: (holders.append(_SessionM(*a, **kw)) or holders[-1])  # type: ignore[assignment]

    page = window.collector_page
    page.keyword_input.setText("kemeja")
    page.target_spin.setValue(1)
    assert page.start_collection() is True

    assert _pump_until(app, lambda: page.active_review_dialog is not None, timeout_ms=5000)
    page.active_review_dialog.approve_btn.click()  # type: ignore[union-attr]

    # Wait until worker blocks on ManualAffiliateLinkDialog, then trigger external Cancel button
    assert _pump_until(app, lambda: page.active_manual_link_dialog is not None, timeout_ms=5000)
    page.cancel_collection()

    assert _pump_until(
        app,
        lambda: not page.is_collecting and page.state_badge.text() == "Cancelled",
        timeout_ms=6000,
    )
    assert holders[0].closed is True
    assert page.active_manual_link_dialog is None
    assert page._worker is None
    assert page._worker_thread is None
    assert window.collector_service.is_running is False

    rows = window.collector_service._db.list_products(keyword="kemeja")
    assert len(rows) == 1
    assert rows[0].collection_status == "cancelled"
    assert rows[0].link_status == "cancelled"
    assert rows[0].drive_status == "skipped"
    assert rows[0].sheets_status == "skipped"
    assert window.collector_service._db.list_unsynced_products() == []

    window.close()
    app.processEvents()
