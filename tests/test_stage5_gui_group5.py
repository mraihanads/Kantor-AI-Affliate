"""Automated tests for Simplified Shopee Session Page (one-click browser login, import, validate, remove)."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from app_gui import create_main_window
from browser.session_manager import AuthCheckResult
from database.db import ProductDatabase, ProductRecord
from utils.exceptions import CollectorTimeoutError

SECRET_COOKIE_VALUE = "FAKE_COOKIE_VALUE_SHOULD_NEVER_APPEAR_123"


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


def _write_state(path: Path, cookie_value: str = SECRET_COOKIE_VALUE) -> Path:
    path.write_text(
        json.dumps(
            {
                "cookies": [
                    {"name": "sid", "value": cookie_value, "domain": ".shopee.co.id", "path": "/"}
                ],
                "origins": [],
            }
        ),
        encoding="utf-8",
    )
    return path


def _all_page_text(page: Any) -> str:
    parts = [
        page.status_badge.text(),
        page.auth_value.text(),
        page.mode_value.text(),
        page.profile_value.text(),
        page.storage_value.text(),
        page.permission_value.text(),
        page.location_value.text(),
        page.validation_badge.text(),
        page.validation_message.text(),
        page.feedback_label.text(),
        page.activity_log_text,
    ]
    return "\n".join(parts)


def _make_window(tmp_path: Path, name: str, picker: Any = None, confirm: Any = None) -> Any:
    window = create_main_window(user_data_dir=tmp_path / name)
    if picker is not None:
        window.session_page._file_picker = picker
    if confirm is not None:
        window.session_page._confirm_fn = confirm
    window.show()
    window.navigate_to("session")
    _get_qapp().processEvents()
    return window


def test_one_click_interactive_browser_login_flow(tmp_path: Path, monkeypatch: Any) -> None:
    """Verify beginner-friendly 'Login Shopee via Browser' + 'Saya Sudah Selesai Login' flow."""
    app = _get_qapp()
    window = _make_window(tmp_path, "SessionBrowserLoginData")
    page = window.session_page
    mgr = window.session_service.session_manager

    def _mock_configure_profile(
        output_fn: Any = print,
        confirm_callback: Any = None,
    ) -> AuthCheckResult:
        output_fn("Membuka profil browser...")
        mgr.browser_profile_dir.mkdir(parents=True, exist_ok=True)
        (mgr.browser_profile_dir / "Preferences").write_text("{}", encoding="utf-8")
        confirmed = confirm_callback() if confirm_callback is not None else True
        if not confirmed:
            return AuthCheckResult(False, False, "Cancelled", "Login dibatalkan.")
        mgr._write_metadata(auth_status="Authenticated", verified=True)
        return AuthCheckResult(True, False, "Authenticated", "Login Shopee berhasil.")

    monkeypatch.setattr(mgr, "configure_browser_profile_session", _mock_configure_profile)

    assert page.start_interactive_login() is True
    assert _pump_until(app, lambda: page._awaiting_login_confirm is True)
    assert page.login_prompt_frame.isVisible() is True
    assert page.confirm_login_btn.isEnabled() is True

    page.confirm_login_btn.click()
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)

    assert page.validation_badge.text() == "Validation Success"
    assert page.status_badge.text() == "Authenticated"
    assert "Terhubung" in window.dashboard_page.shopee_status_card.badge_label.text()
    window.close()


def test_session_page_missing_session_and_invalid_file_and_import_flow(tmp_path: Path) -> None:
    chosen: dict[str, str] = {"path": ""}
    confirms: list[str] = []
    answer = {"value": True}

    def _confirm(title: str, text: str) -> bool:
        confirms.append(title)
        return answer["value"]

    window = _make_window(tmp_path, "SessionImportData", picker=lambda: chosen["path"], confirm=_confirm)
    page = window.session_page

    assert window.current_page_key == "session"
    assert page.status_badge.text() == "Not Configured"
    assert page.profile_value.text() == "Tidak ditemukan"
    assert page.storage_value.text() == "Tidak ditemukan"
    assert page.validation_badge.text() == "Belum Divalidasi"
    assert window.collector_page.session_hint_label.isHidden() is False

    assert page.validate_session() is False
    assert page.validation_badge.text() == "Not Configured"
    assert page.is_busy is False

    assert page.remove_session() is False
    assert confirms == []

    window.collector_page.keyword_input.setText("sepatu")
    assert window.collector_page.start_collection() is False
    assert "Sesi Shopee belum tersedia" in window.collector_page.validation_error_label.text()

    chosen["path"] = ""
    assert page.import_session() is False

    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    chosen["path"] = str(bad)
    assert page.import_session() is False
    assert "ditolak" in page.feedback_label.text().lower()
    assert window.session_service.has_any_session_data() is False

    chosen["path"] = "https://evil.example.com/state.json"
    assert page.import_session() is False
    assert window.session_service.has_any_session_data() is False

    good = _write_state(tmp_path / "good.json")
    chosen["path"] = str(good)
    assert page.import_session() is True
    assert confirms == []
    assert page.status_badge.text().startswith("Imported")
    assert page.storage_value.text() == "Tersedia"
    assert "berhasil diimpor" in page.feedback_label.text()

    assert "Sesi Tersimpan" in window.dashboard_page.shopee_status_card.badge_label.text()
    assert window.collector_page.session_hint_label.isHidden() is True

    store = window.config_service.get_config().storage_state_path
    original_bytes = store.read_bytes()
    other = _write_state(tmp_path / "other.json", "ANOTHER_FAKE_VALUE_999")
    chosen["path"] = str(other)
    answer["value"] = False
    assert page.import_session() is False
    assert confirms == ["Ganti Sesi yang Ada?"]
    assert store.read_bytes() == original_bytes

    answer["value"] = True
    assert page.import_session() is True
    assert store.read_bytes() != original_bytes

    text = _all_page_text(page)
    assert SECRET_COOKIE_VALUE not in text
    assert "ANOTHER_FAKE_VALUE_999" not in text

    window.close()


def test_session_validation_async_results_timeout_and_lifecycle(tmp_path: Path, monkeypatch: Any) -> None:
    app = _get_qapp()
    window = _make_window(tmp_path, "SessionValidateData")
    page = window.session_page
    mgr = window.session_service.session_manager
    window.session_service.import_storage_state(_write_state(tmp_path / "s.json"))
    page.refresh_status()

    gate = threading.Event()
    tids: list[int] = []
    outcome: dict[str, Any] = {}

    def _fake_verify() -> AuthCheckResult:
        tids.append(threading.get_ident())
        gate.wait(timeout=5)
        kind = outcome["kind"]
        if kind == "timeout":
            raise CollectorTimeoutError("Koneksi timeout saat memverifikasi sesi.")
        if kind == "unknown":
            raise RuntimeError("boom Bearer ya29.LEAKED_TOKEN SPC_EC=LEAKED_COOKIE")
        res = outcome["result"]
        mgr._write_metadata(auth_status=res.status_label, verified=True)
        return res

    monkeypatch.setattr(mgr, "verify_live_session", _fake_verify)

    def _run(kind: str, result: AuthCheckResult | None = None) -> None:
        gate.clear()
        outcome["kind"] = kind
        outcome["result"] = result
        assert page.validate_session() is True
        assert page.validation_badge.text() == "Validating..."
        assert page.is_busy is True
        assert page.validate_btn.isEnabled() is False
        assert page.import_btn.isEnabled() is False
        assert page.validate_session() is False
        app.processEvents()
        gate.set()
        assert _pump_until(app, lambda: not page.is_busy and page._thread is None)

    _run("ok", AuthCheckResult(True, False, "Authenticated", "Sesi Shopee Affiliate valid dan aktif."))
    assert page.validation_badge.text() == "Validation Success"
    assert page.status_badge.text() == "Authenticated"
    assert page.validated_value.text() != "-"
    assert tids and tids[-1] != threading.get_ident()
    assert page._worker is None

    _run("ok", AuthCheckResult(False, False, "Expired / Login Required", "Sesi kedaluwarsa."))
    assert page.validation_badge.text() == "Authentication Expired"

    _run("ok", AuthCheckResult(False, True, "Verification Required", "CAPTCHA terdeteksi."))
    assert page.validation_badge.text() == "Verification Required"

    _run("ok", AuthCheckResult(False, False, "Unverified Redirect", "Dialihkan."))
    assert page.validation_badge.text() == "Validation Failed"

    _run("timeout")
    assert page.validation_badge.text() == "Validation Timeout"

    _run("unknown")
    assert page.validation_badge.text() == "Unknown Error"
    assert "LEAKED_TOKEN" not in _all_page_text(page)
    assert "LEAKED_COOKIE" not in _all_page_text(page)

    gate.clear()
    outcome["kind"] = "ok"
    outcome["result"] = AuthCheckResult(True, False, "Authenticated", "ok")
    assert page.validate_session() is True
    window.collector_page.keyword_input.setText("sepatu")
    assert window.collector_page.start_collection() is False
    assert "Koneksi Shopee" in window.collector_page.validation_error_label.text()
    gate.set()
    assert _pump_until(app, lambda: not page.is_busy)

    gate.clear()
    assert page.validate_session() is True
    threading.Timer(0.15, gate.set).start()
    page.shutdown_worker_safely(wait_ms=4000)
    assert _pump_until(app, lambda: page._thread is None)

    window.close()


def test_remove_session_confirmation_success_failure_and_isolation(tmp_path: Path, monkeypatch: Any) -> None:
    app = _get_qapp()
    answer = {"value": False}
    window = _make_window(tmp_path, "SessionRemoveData", confirm=lambda t, x: answer["value"])
    page = window.session_page

    db = ProductDatabase(window.config_service.get_config().db_path)
    db.insert_product(
        ProductRecord(keyword="sepatu", product_title="Sepatu Aman", collection_status="collected")
    )
    shot = window.config_service.get_config().screenshot_dir / "keep.png"
    shot.parent.mkdir(parents=True, exist_ok=True)
    shot.write_bytes(b"png")

    window.session_service.import_storage_state(_write_state(tmp_path / "s.json"))
    page.refresh_status()
    store = window.config_service.get_config().storage_state_path
    assert store.exists()

    assert page.remove_session() is False
    assert store.exists()
    assert "dibatalkan" in page.feedback_label.text()

    answer["value"] = True

    def _boom() -> None:
        raise PermissionError(r"C:\secret\path\session\storage_state.json " + SECRET_COOKIE_VALUE)

    monkeypatch.setattr(window.session_service.session_manager, "reset_session", _boom)
    assert page.remove_session() is True
    assert _pump_until(app, lambda: not page.is_busy)
    assert "gagal" in page.feedback_label.text().lower()
    assert SECRET_COOKIE_VALUE not in _all_page_text(page)
    assert r"C:\secret" not in _all_page_text(page)
    assert store.exists()
    monkeypatch.undo()

    assert page.remove_session() is True
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)
    assert not store.exists()
    assert page.status_badge.text() == "Not Configured"
    assert page.validation_badge.text() == "Belum Divalidasi"
    assert "Belum Terhubung" in window.dashboard_page.shopee_status_card.badge_label.text()
    assert window.collector_page.session_hint_label.isHidden() is False
    window.collector_page.keyword_input.setText("sepatu")
    assert window.collector_page.start_collection() is False

    assert len(window.collector_service.list_products()) == 1
    assert shot.exists()

    window.close()


def test_session_page_theme_navigation_and_close_cleanup(tmp_path: Path) -> None:
    app = _get_qapp()
    window = _make_window(tmp_path, "SessionThemeData")
    window.toggle_theme()
    assert window.theme_manager.mode == "light"
    window.session_page.set_theme_mode("light")
    window.toggle_theme()
    for key in ("dashboard", "collector", "products", "history", "session", "settings"):
        window.navigate_to(key)
        app.processEvents()
    window.navigate_to("session")
    assert window.session_page.refresh_status() is not None
    window.close()
    assert window.session_page._thread is None
