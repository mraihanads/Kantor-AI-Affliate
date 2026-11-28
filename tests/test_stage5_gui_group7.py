"""Automated tests for Phase B Group 7: Settings Page, Theme Persistence, Safe Maintenance, and Cross-Page Integration."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from app_gui import create_main_window
from database.db import ProductDatabase, ProductRecord
from services.config_service import ConfigService
from tests.test_stage3_product_collector import _MockOfferCard, _MockProductOfferPage
from utils.exceptions import InvalidInputError

HIDDEN_COOKIE = "SPC_EC_SECRET_COOKIE_VALUE_777"
HIDDEN_SECRET = "GOCSPX-SETTINGS_NEVER_SHOW_999"
HIDDEN_TOKEN = "ya29.SETTINGS_NEVER_SHOW_888"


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


def _collect_settings_text(page: Any) -> str:
    parts = [
        page.status_badge.text(),
        page.feedback_label.text(),
        page.app_info_value.text(),
        page.env_info_value.text(),
        page.user_data_path_value.text(),
        page.db_path_value.text(),
        page.screenshot_dir_value.text(),
        page.log_dir_value.text(),
        page.session_summary_label.text(),
        page.google_summary_label.text(),
        page.storage_usage_label.text(),
    ]
    return "\n".join(parts)


def test_settings_page_init_load_paths_open_folders_and_sanitization(
    tmp_path: Path,
) -> None:
    """Verify initialization, pre-existing config load, path displays, Open Folder actions, and zero secret exposure."""
    app = _get_qapp()
    user_dir = tmp_path / "SettingsInitData"

    # Pre-seed persisted user settings via ConfigService
    pre_svc = ConfigService(user_data_dir=user_dir)
    pre_svc.update_settings(
        headless=True,
        browser_channel="chrome",
        session_mode="storage_state",
        cleanup_local_screenshots=True,
        auto_sync_google=False,
        max_products_per_keyword=120,
        default_target_products=9,
        max_scroll_attempts=22,
        navigation_timeout_ms=42000,
        action_timeout_ms=19000,
        log_level="WARNING",
        theme_mode="light",
    )

    window = create_main_window(user_data_dir=user_dir)

    # Seed local session & Google credentials containing secrets to verify Settings never exposes them
    state_seed = tmp_path / "seed_state.json"
    state_seed.write_text(
        json.dumps(
            {
                "cookies": [
                    {
                        "name": "SPC_EC",
                        "value": HIDDEN_COOKIE,
                        "domain": ".shopee.co.id",
                        "path": "/",
                    }
                ],
                "origins": [],
            }
        ),
        encoding="utf-8",
    )
    window.session_service.import_storage_state(state_seed)

    cred_seed = tmp_path / "seed_cred.json"
    cred_seed.write_text(
        json.dumps(
            {
                "installed": {
                    "client_id": "123.apps.googleusercontent.com",
                    "project_id": "p",
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "client_secret": HIDDEN_SECRET,
                }
            }
        ),
        encoding="utf-8",
    )
    window.google_service.import_credentials_file(cred_seed)

    opened_dirs: list[Path] = []
    open_succeeds = {"ok": True}

    def _mock_open_folder(p: Path) -> bool:
        opened_dirs.append(p)
        return open_succeeds["ok"]

    page = window.settings_page
    page._folder_opener = _mock_open_folder

    window.show()
    window.navigate_to("settings")
    assert _pump_until(app, lambda: not page.is_maintenance_busy)

    # 1. Persisted Light Mode & settings loaded accurately
    assert window.current_page_key == "settings"
    assert window.theme_manager.mode == "light"
    assert page.default_target_spin.value() == 9
    assert page.max_products_spin.value() == 120
    assert page.max_scroll_spin.value() == 22
    assert page.browser_channel_combo.currentData() == "chrome"
    assert page.nav_timeout_spin.value() == 42000
    assert page.action_timeout_spin.value() == 19000
    assert page.log_level_combo.currentData() == "WARNING"
    assert page.headless_checkbox.isChecked() is True
    assert page.session_mode_combo.currentData() == "storage_state"
    assert page.theme_combo.currentData() == "light"
    assert page.auto_sync_google_checkbox.isChecked() is False
    assert page.cleanup_screenshots_checkbox.isChecked() is True
    assert page.has_unsaved_changes is False
    assert page.status_badge.text() == "Saved"

    # 2. Path displays match ConfigService paths
    cfg = window.config_service.get_config()
    assert Path(page.user_data_path_value.text()) == user_dir.resolve()
    assert Path(page.db_path_value.text()) == cfg.db_path
    assert Path(page.screenshot_dir_value.text()) == cfg.screenshot_dir
    assert Path(page.log_dir_value.text()) == cfg.log_dir

    # 3. Open Folder behavior (User Data, DB parent, Screenshots, Logs + failure handling)
    assert page.open_user_data_folder() is True
    assert page.open_database_folder() is True
    assert page.open_screenshot_folder() is True
    assert page.open_log_folder() is True
    assert opened_dirs == [
        user_dir.resolve(),
        cfg.db_path.parent.resolve(),
        cfg.screenshot_dir.resolve(),
        cfg.log_dir.resolve(),
    ]

    open_succeeds["ok"] = False
    assert page.open_log_folder() is False
    assert "gagal" in page.feedback_label.text().lower()

    # 4. Navigation shortcuts to Session & Google pages
    page.goto_session_btn.click()
    app.processEvents()
    assert window.current_page_key == "session"

    window.navigate_to("settings")
    page.goto_google_btn.click()
    app.processEvents()
    assert window.current_page_key == "google"

    # 5. Sensitive data sanitization
    window.navigate_to("settings")
    ui_text = _collect_settings_text(page)
    assert HIDDEN_COOKIE not in ui_text
    assert HIDDEN_SECRET not in ui_text
    assert "storage_state.json" not in page.user_data_path_value.text()
    assert "google_credentials.json" not in ui_text

    window.close()


def test_save_reset_validation_failed_save_and_theme_persistence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Save Settings, Reset Changes, Invalid settings rejection, Failed save handling, and Theme persistence."""
    app = _get_qapp()
    user_dir = tmp_path / "SettingsSaveResetData"
    window = create_main_window(user_data_dir=user_dir)
    window.show()
    window.navigate_to("settings")
    page = window.settings_page
    assert _pump_until(app, lambda: not page.is_maintenance_busy)

    # 1. Modify form controls -> dirty state -> Reset Changes restores saved values
    assert page.default_target_spin.value() == 5
    page.default_target_spin.setValue(18)
    page.headless_checkbox.setChecked(True)
    assert page.has_unsaved_changes is True
    assert page.status_badge.text() == "Unsaved Changes"

    page.reset_changes_btn.click()
    app.processEvents()
    assert page.has_unsaved_changes is False
    assert page.default_target_spin.value() == 5
    assert page.headless_checkbox.isChecked() is False
    assert page.status_badge.text() == "Saved"

    # 2. Invalid settings rejection (default_target > max_products & invalid parameter via ConfigService)
    page.max_products_spin.setValue(10)
    page.default_target_spin.setValue(25)
    assert page.save_settings() is False
    assert page.status_badge.text() == "Validation Error"
    assert window.config_service.get_config().max_products_per_keyword == 500

    assert page.save_settings(
        default_target_products=5,
        max_products_per_keyword=100,
        browser_channel="invalid_browser",
    ) is False
    assert page.status_badge.text() == "Validation Error"

    with pytest.raises(InvalidInputError):
        window.config_service.update_settings(navigation_timeout_ms=200)

    # 3. Failed save handling (disk write error with secret in exception text -> sanitized & no crash)
    page.reset_unsaved_changes()
    page.default_target_spin.setValue(8)

    def _failing_update(**_kw: Any) -> Any:
        raise PermissionError(
            f"Access denied writing .env Bearer {HIDDEN_TOKEN} secret={HIDDEN_SECRET}"
        )

    monkeypatch.setattr(window.config_service, "update_settings", _failing_update)
    assert page.save_settings() is False
    assert page.status_badge.text() == "Save Failed"
    assert HIDDEN_TOKEN not in _collect_settings_text(page)
    assert HIDDEN_SECRET not in _collect_settings_text(page)
    monkeypatch.undo()

    # 4. Valid Save Settings + Theme change to Light Mode -> persists across restart!
    page.max_products_spin.setValue(75)
    page.default_target_spin.setValue(12)
    page.max_scroll_spin.setValue(18)
    page.headless_checkbox.setChecked(True)
    page.theme_combo.setCurrentIndex(page.theme_combo.findData("light"))
    assert page.save_settings() is True
    assert page.status_badge.text() == "Saved"
    assert window.theme_manager.mode == "light"

    # Toggling theme from Sidebar also syncs Settings combo & persists back to 'dark'
    window.toggle_theme()
    assert window.theme_manager.mode == "dark"
    assert page.theme_combo.currentData() == "dark"
    assert window.config_service.get_config().theme_mode == "dark"

    # Switch to Light via Sidebar and verify a brand-new MainWindow restores Light Mode
    window.toggle_theme()
    assert window.config_service.get_config().theme_mode == "light"
    window.close()

    window2 = create_main_window(user_data_dir=user_dir)
    window2.show()
    assert _pump_until(app, lambda: not window2.settings_page.is_maintenance_busy)
    assert window2.theme_manager.mode == "light"
    assert window2.settings_page.default_target_spin.value() == 12
    assert window2.settings_page.max_products_spin.value() == 75
    window2.close()


def test_collector_integration_and_safe_temp_file_maintenance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify CollectorPage reacts to Settings changes (default target, max limit, auto_sync_google) and safe temp cleanup."""
    app = _get_qapp()
    user_dir = tmp_path / "SettingsCollectorMaintData"
    confirm_reply = {"ok": False}

    window = create_main_window(user_data_dir=user_dir)
    page = window.settings_page
    page._confirm_fn = lambda _t, _m: confirm_reply["ok"]

    # Seed real product, screenshot, session, credentials, AND leftover .tmp files
    cfg = window.config_service.get_config()
    db = ProductDatabase(cfg.db_path)
    db.insert_product(
        ProductRecord(
            keyword="sepatu",
            product_title="Sepatu Aman Tidak Terhapus",
            collection_status="collected",
        )
    )

    real_png = cfg.screenshot_dir / "sepatu" / "keep_001.png"
    real_png.parent.mkdir(parents=True, exist_ok=True)
    img = QImage(100, 100, QImage.Format.Format_ARGB32)
    img.fill(QColor("#5CE67E"))
    assert img.save(str(real_png), "PNG")

    seed_state = tmp_path / "shopee.json"
    seed_state.write_text(
        json.dumps(
            {
                "cookies": [
                    {"name": "sid", "value": "v", "domain": ".shopee.co.id", "path": "/"}
                ],
                "origins": [],
            }
        ),
        encoding="utf-8",
    )
    window.session_service.import_storage_state(seed_state)

    temp_1 = cfg.session_dir / ".tmp_sess_stale1"
    temp_2 = cfg.google_credentials_path.parent / ".tmp_gtok_stale2"
    temp_3 = user_dir / "orphan_write.tmp"
    for tf in (temp_1, temp_2, temp_3):
        tf.write_bytes(b"temporary leftover bytes")

    window.show()
    window.navigate_to("settings")
    assert _pump_until(app, lambda: not page.is_maintenance_busy)
    assert "Screenshots: 1 file" in page.storage_usage_label.text()
    assert "Temporary (.tmp): 3 file" in page.storage_usage_label.text()

    # 1. Cancel Clear Temporary Files -> keeps .tmp files intact
    confirm_reply["ok"] = False
    assert page.clear_temporary_files() is False
    assert temp_1.exists() and temp_2.exists() and temp_3.exists()

    # 2. Confirm Clear Temporary Files -> deletes ONLY .tmp files; preserves DB, PNG, and Session!
    confirm_reply["ok"] = True
    assert page.clear_temporary_files() is True
    assert _pump_until(app, lambda: not page.is_maintenance_busy)
    assert not temp_1.exists()
    assert not temp_2.exists()
    assert not temp_3.exists()
    assert "Temporary (.tmp): 0 file" in page.storage_usage_label.text()
    assert len(window.collector_service.list_products()) == 1
    assert real_png.exists()
    assert cfg.storage_state_path.exists()

    # 3. Collector Settings Integration: update default_target=11, max_products=60, auto_sync_google=False
    page.max_products_spin.setValue(60)
    page.default_target_spin.setValue(11)
    page.auto_sync_google_checkbox.setChecked(False)
    assert page.save_settings() is True

    c_page = window.collector_page
    assert c_page.target_spin.maximum() == 60
    assert c_page.target_spin.value() == 11

    # Verify auto_sync_google=False prevents CollectorWorker from calling GoogleService.sync_products
    sync_called: list[bool] = []
    monkeypatch.setattr(
        window.google_service,
        "sync_products",
        lambda *_a, **_kw: sync_called.append(True),
    )
    monkeypatch.setattr(
        window.google_service,
        "is_ready_for_sync",
        lambda: (True, "Ready"),
    )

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
                        "Kacamata Hitam Polarized",
                        shop_id=66,
                        item_id=9101,
                        short_link="https://s.shopee.co.id/kacamata9101",
                    )
                ]
            )

    window.collector_service._browser_session_cls = _MockBrowserSession  # type: ignore[assignment]

    window.navigate_to("collector")
    c_page.keyword_input.setText("kacamata")
    c_page.target_spin.setValue(1)
    assert c_page.start_collection() is True
    assert _pump_until(app, lambda: c_page.active_review_dialog is not None)
    assert c_page.active_review_dialog is not None
    c_page.active_review_dialog.approve_btn.click()
    assert _pump_until(
        app,
        lambda: c_page.state_badge.text() == "Completed" and not c_page.is_collecting,
    )
    assert sync_called == []  # Respected auto_sync_google=False!

    window.close()
    assert page._maint_thread is None
