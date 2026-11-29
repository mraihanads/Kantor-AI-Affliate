"""Automated tests for Phase B Kelompok 2: CollectorPage, QThread Worker, Signals, Progress, Cancel, and Live Log."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from app_gui import create_main_window
from gui.log_bridge import attach_gui_log_bridge, sanitize_gui_log_text
from gui.theme import ThemeManager
from tests.test_stage3_product_collector import _MockOfferCard, _MockProductOfferPage
from utils.exceptions import InvalidInputError, SessionExpiredError


def _get_qapp() -> QApplication:
    inst = QApplication.instance()
    if isinstance(inst, QApplication):
        return inst
    return QApplication([])


def _pump_until(app: QApplication, predicate: Any, timeout_ms: int = 6000) -> bool:
    """Non-blocking Qt event loop waiter for QThread worker tests."""
    if predicate():
        return True

    loop = QEventLoop()
    check_timer = QTimer()
    check_timer.setInterval(25)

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


def test_collector_page_init_validation_and_log_sanitization(tmp_path: Path) -> None:
    app = _get_qapp()
    window = create_main_window(user_data_dir=tmp_path / "CollectorInitData")
    window.show()
    window.navigate_to("collector")
    app.processEvents()

    page = window.collector_page
    assert window.current_page_key == "collector"
    assert page.state_badge.text() == "Idle"
    assert page.start_btn.isEnabled() is True
    assert page.cancel_btn.isEnabled() is False

    # Initial startup log arrived via GuiLogBridgeHandler without duplicates
    initial_logs = page.log_view.toPlainText()
    assert "Desktop GUI initialized" in initial_logs
    logger = window.collector_service._logger
    same_bridge = attach_gui_log_bridge(logger)
    assert same_bridge is window.log_bridge

    # Clear display log works
    page.clear_log_btn.click()
    app.processEvents()
    assert page.log_view.toPlainText() == ""

    # Empty / short keyword validation prevents starting worker
    page.keyword_input.setText(" ")
    assert page.start_collection() is False
    assert page.validation_error_label.isVisible() is True
    assert page.is_collecting is False

    # Target count validation check
    with pytest.raises(InvalidInputError):
        page.validate_inputs("sepatu pria", 0)
    with pytest.raises(InvalidInputError):
        page.validate_inputs("sepatu pria", 99999)

    # Secret redaction check on log bridge
    leaked = (
        'Error Bearer ya29.SECRET_ACCESS_123 SPC_EC=COOKIE_SECRET_999 '
        '"client_secret":"GOCSPX-HIDDEN_SECRET"'
    )
    cleaned = sanitize_gui_log_text(leaked)
    assert "SECRET_ACCESS_123" not in cleaned
    assert "COOKIE_SECRET_999" not in cleaned
    assert "HIDDEN_SECRET" not in cleaned

    window.close()


def test_worker_lifecycle_signals_progress_and_cleanup(tmp_path: Path) -> None:
    app = _get_qapp()
    window = create_main_window(user_data_dir=tmp_path / "WorkerRunData")
    _seed_local_session(window, tmp_path)
    window.show()
    window.navigate_to("collector")
    app.processEvents()

    cards = [
        _MockOfferCard(
            "Sepatu Sneakers Putih",
            shop_id=11,
            item_id=201,
            short_link="https://s.shopee.co.id/guiWorkerLink1",
        ),
        _MockOfferCard(
            "Sepatu Running Hitam",
            shop_id=11,
            item_id=202,
            short_link="https://s.shopee.co.id/guiWorkerLink2",
        ),
    ]
    mock_offer_page = _MockProductOfferPage(cards=cards)
    observed_worker_tids: list[int] = []

    class _MockBrowserSession:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            self._tid: int | None = None

        def __enter__(self) -> "_MockBrowserSession":
            self._tid = threading.get_ident()
            observed_worker_tids.append(self._tid)
            return self

        def __exit__(self, *_a: Any, **_kw: Any) -> None:
            assert threading.get_ident() == self._tid

        def verify_shopee_offer_access(self) -> _MockProductOfferPage:
            observed_worker_tids.append(threading.get_ident())
            return mock_offer_page

    window.collector_service._browser_session_cls = _MockBrowserSession  # type: ignore[assignment]

    page = window.collector_page
    observed_progress: list[tuple[int, int, int, int]] = []

    page.keyword_input.setText("sepatu")
    page.target_spin.setValue(2)
    started = page.start_collection()
    assert started is True

    # Connect observer to active worker progress signal
    assert page._worker is not None
    page._worker.progress_changed.connect(
        lambda done, total, coll, tgt: observed_progress.append((done, total, coll, tgt))
    )

    # Worker pauses at Review Gate before affiliate link generation
    review_ready = _pump_until(
        app,
        lambda: page.active_review_dialog is not None,
        timeout_ms=6000,
    )
    assert review_ready is True
    assert page.active_review_dialog is not None
    page.active_review_dialog.approve_btn.click()

    finished_ok = _pump_until(
        app,
        lambda: page.state_badge.text() == "Completed" and not page.is_collecting,
        timeout_ms=6000,
    )
    assert finished_ok is True

    # Verify Playwright executed strictly on background QThread (not GUI main thread)
    assert len(set(observed_worker_tids)) == 1
    assert observed_worker_tids[0] != threading.get_ident()

    # Verify real progress updates, summary, live logs, dashboard sync, and worker cleanup
    assert any(coll == 2 and tgt == 2 for (_d, _t, coll, tgt) in observed_progress)
    assert page.progress_bar.value() == 100
    assert page.counter_label.text() == "2 / 2"
    assert "Link Affiliate Berhasil: 2" in page.summary_body_label.text()
    assert "Products collected: 2" in page.log_view.toPlainText()
    assert page._worker is None
    assert page._worker_thread is None
    assert page.start_btn.isEnabled() is True
    assert page.cancel_btn.isEnabled() is False

    # Dashboard automatically reflects newly collected items
    assert window.dashboard_page.total_products_card.value_label.text() == "2"

    window.close()


def test_duplicate_prevention_cooperative_cancel_and_error_handling(
    tmp_path: Path,
) -> None:
    app = _get_qapp()
    window = create_main_window(user_data_dir=tmp_path / "CancelAndErrData")
    _seed_local_session(window, tmp_path)
    window.show()
    window.navigate_to("collector")
    app.processEvents()

    page = window.collector_page
    entered_browser = threading.Event()
    allow_proceed = threading.Event()

    class _ControllableBrowserSession:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            self.closed = False

        def __enter__(self) -> "_ControllableBrowserSession":
            return self

        def __exit__(self, *_a: Any, **_kw: Any) -> None:
            self.closed = True

        def verify_shopee_offer_access(self) -> _MockProductOfferPage:
            entered_browser.set()
            allow_proceed.wait(timeout=4.0)
            return _MockProductOfferPage(
                cards=[_MockOfferCard("Tas Wanita A", shop_id=5, item_id=99)]
            )

    created_sessions: list[_ControllableBrowserSession] = []

    def _session_factory(*args: Any, **kwargs: Any) -> _ControllableBrowserSession:
        inst = _ControllableBrowserSession(*args, **kwargs)
        created_sessions.append(inst)
        return inst

    window.collector_service._browser_session_cls = _session_factory  # type: ignore[assignment]

    page.keyword_input.setText("tas wanita")
    page.target_spin.setValue(3)
    assert page.start_collection() is True

    # Wait until worker is inside BrowserSession while keeping GUI responsive
    assert _pump_until(app, entered_browser.is_set, timeout_ms=4000)

    # 1. Duplicate collection prevention while running
    assert page.is_collecting is True
    assert page.start_btn.isEnabled() is False
    assert page.start_collection() is False

    # 2. Cooperative cancellation from Cancel button
    page.cancel_btn.click()
    allow_proceed.set()

    cancelled_ok = _pump_until(
        app,
        lambda: page.state_badge.text() == "Cancelled" and not page.is_collecting,
        timeout_ms=5000,
    )
    assert cancelled_ok is True
    assert created_sessions[0].closed is True
    assert page._worker is None
    assert page._worker_thread is None

    # 3. Error handling with sensitive token sanitization
    class _FailingBrowserSession:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def __enter__(self) -> "_FailingBrowserSession":
            return self

        def __exit__(self, *_a: Any, **_kw: Any) -> None:
            return None

        def verify_shopee_offer_access(self) -> Any:
            raise SessionExpiredError(
                "Sesi berakhir Bearer ya29.LEAKED_TOKEN_999 SPC_EC=LEAKED_COOKIE_777"
            )

    window.collector_service._browser_session_cls = _FailingBrowserSession  # type: ignore[assignment]

    page.keyword_input.setText("jaket")
    page.target_spin.setValue(1)
    assert page.start_collection() is True

    failed_ok = _pump_until(
        app,
        lambda: page.state_badge.text() == "Failed" and not page.is_collecting,
        timeout_ms=5000,
    )
    assert failed_ok is True
    assert "LEAKED_TOKEN_999" not in page.summary_body_label.text()
    assert "LEAKED_COOKIE_777" not in page.summary_body_label.text()
    assert "LEAKED_TOKEN_999" not in page.log_view.toPlainText()
    assert page.start_btn.isEnabled() is True

    window.close()


def test_collector_page_target_spinbox_visible_and_stepper_controls(tmp_path: Path) -> None:
    """Regression test: Target Jumlah Produk QSpinBox keeps visible lineEdit width (>50px) under QSS."""
    app = _get_qapp()
    test_root = tmp_path / "IsolatedTargetUiTest"
    window = create_main_window(
        theme_manager=ThemeManager("dark"),
        test_mode=True,
        test_data_dir=test_root,
    )
    try:
        window.show()
        window.navigate_to("collector")
        app.processEvents()

        page = window.collector_page
        line_edit = page.target_spin.lineEdit()
        assert line_edit is not None
        assert page.target_spin.property("noSpinButtons") is True
        assert line_edit.isVisible() is True
        assert line_edit.width() > 50
        assert page.target_spin.value() == 5
        assert line_edit.text() == "5"

        # Clicking '+' increments 5 -> 6 and updates visible text & validate_inputs()
        page.keyword_input.setText("jam tangan pria")
        page.plus_target_btn.click()
        app.processEvents()
        assert page.target_spin.value() == 6
        assert line_edit.text() == "6"
        assert line_edit.width() > 50
        kw_plus, target_plus = page.validate_inputs()
        assert kw_plus == "jam tangan pria"
        assert target_plus == 6

        # Clicking '-' decrements 6 -> 5 and updates visible text & validate_inputs()
        page.minus_target_btn.click()
        app.processEvents()
        assert page.target_spin.value() == 5
        assert line_edit.text() == "5"
        assert line_edit.width() > 50
        kw_minus, target_minus = page.validate_inputs()
        assert kw_minus == "jam tangan pria"
        assert target_minus == 5

        # Also remains visible after toggling theme to light and back
        window.apply_theme_mode("light", persist=False)
        app.processEvents()
        assert line_edit.width() > 50
        assert line_edit.text() == "5"

        # Settings QSpinBox keeps default spin behavior untouched
        window.navigate_to("settings")
        app.processEvents()
        settings_spin = window.settings_page.default_target_spin
        assert settings_spin.property("noSpinButtons") is not True
        settings_le = settings_spin.lineEdit()
        assert settings_le is not None
        assert settings_le.width() > 30
        assert settings_le.text() == "5"
    finally:
        window.close()
