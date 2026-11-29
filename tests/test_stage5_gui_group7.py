"""Automated tests for Minimalist 'Pengaturan' Page (ToggleSwitches, Theme Persistence, Open Folder, Collector Integration)."""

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
        page.user_data_path_value.text(),
    ]
    return "\n".join(parts)


def test_settings_page_minimalist_init_toggles_paths_and_sanitization(
    tmp_path: Path,
) -> None:
    """Verify minimalist Pengaturan loads persisted preferences, opens folders safely, and never leaks secrets."""
    app = _get_qapp()
    user_dir = tmp_path / "SettingsInitData"

    pre_svc = ConfigService(user_data_dir=user_dir)
    pre_svc.update_settings(
        cleanup_local_screenshots=True,
        auto_sync_google=False,
        default_target_products=9,
        theme_mode="light",
    )

    window = create_main_window(user_data_dir=user_dir)

    # Seed session & Google credentials containing secrets to verify Settings never exposes them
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
    app.processEvents()

    assert window.current_page_key == "settings"
    assert window.theme_manager.mode == "light"
    assert page.default_target_spin.value() == 9
    assert page.auto_sync_google_checkbox.isChecked() is False
    assert page.cleanup_screenshots_checkbox.isChecked() is True
    assert page.dark_mode_toggle.isChecked() is False
    assert page.has_unsaved_changes is False
    assert page.status_badge.text() == "Tersimpan"

    cfg = window.config_service.get_config()
    assert Path(page.user_data_path_value.text()) == user_dir.resolve()

    page.open_data_folder_btn.click()
    app.processEvents()
    assert opened_dirs == [user_dir.resolve()]
    assert page.open_screenshot_folder() is True
    assert opened_dirs[-1] == cfg.screenshot_dir.resolve()

    open_succeeds["ok"] = False
    assert page.open_log_folder() is False
    assert "gagal" in page.feedback_label.text().lower()

    ui_text = _collect_settings_text(page)
    assert HIDDEN_COOKIE not in ui_text
    assert HIDDEN_SECRET not in ui_text
    assert "storage_state.json" not in ui_text
    assert "google_credentials.json" not in ui_text

    window.close()


def test_save_reset_validation_failed_save_and_theme_persistence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _get_qapp()
    user_dir = tmp_path / "SettingsSaveResetData"
    window = create_main_window(user_data_dir=user_dir)
    window.show()
    window.navigate_to("settings")
    page = window.settings_page
    app.processEvents()

    assert page.default_target_spin.value() == 5
    page.default_target_spin.setValue(18)
    page.auto_sync_google_checkbox.setChecked(False)
    assert page.has_unsaved_changes is True
    assert page.status_badge.text() == "Belum Disimpan"

    page.reset_changes_btn.click()
    app.processEvents()
    assert page.has_unsaved_changes is False
    assert page.default_target_spin.value() == 5
    assert page.auto_sync_google_checkbox.isChecked() is True
    assert page.status_badge.text() == "Tersimpan"

    assert page.save_settings(browser_channel="invalid_browser") is False
    assert page.status_badge.text() == "Input Tidak Valid"

    with pytest.raises(InvalidInputError):
        window.config_service.update_settings(navigation_timeout_ms=200)

    # Disk write failure with secret in exception text -> sanitized & no crash
    page.default_target_spin.setValue(8)

    def _failing_update(**_kw: Any) -> Any:
        raise PermissionError(
            f"Access denied writing .env Bearer {HIDDEN_TOKEN} secret={HIDDEN_SECRET}"
        )

    monkeypatch.setattr(window.config_service, "update_settings", _failing_update)
    assert page.save_settings() is False
    assert page.status_badge.text() == "Gagal Menyimpan"
    assert HIDDEN_TOKEN not in _collect_settings_text(page)
    assert HIDDEN_SECRET not in _collect_settings_text(page)
    monkeypatch.undo()

    # Valid Save Settings + Toggle to Light Mode -> persists across restart!
    page.default_target_spin.setValue(12)
    page.dark_mode_toggle.setChecked(False)
    assert page.save_settings() is True
    assert page.status_badge.text() == "Tersimpan"
    assert window.theme_manager.mode == "light"

    # Toggling theme from Sidebar syncs Settings toggle & persists
    window.toggle_theme()
    assert window.theme_manager.mode == "dark"
    assert page.dark_mode_toggle.isChecked() is True
    assert window.config_service.get_config().theme_mode == "dark"

    window.toggle_theme()
    assert window.config_service.get_config().theme_mode == "light"
    window.close()

    window2 = create_main_window(user_data_dir=user_dir)
    window2.show()
    app.processEvents()
    assert window2.theme_manager.mode == "light"
    assert window2.settings_page.default_target_spin.value() == 12
    window2.close()


def test_collector_integration_and_config_service_safe_temp_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _get_qapp()
    user_dir = tmp_path / "SettingsCollectorMaintData"

    window = create_main_window(user_data_dir=user_dir)
    page = window.settings_page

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
    img.fill(QColor("#635BFF"))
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

    # ConfigService safe temp cleanup still preserved in backend
    temp_1 = cfg.session_dir / ".tmp_sess_stale1"
    temp_1.write_bytes(b"temporary leftover bytes")
    removed_count = window.config_service.clear_temporary_files()
    assert removed_count == 1
    assert not temp_1.exists()
    assert real_png.exists()
    assert cfg.storage_state_path.exists()

    window.show()
    window.navigate_to("settings")
    page.default_target_spin.setValue(11)
    page.auto_sync_google_checkbox.setChecked(False)
    assert page.save_settings() is True

    c_page = window.collector_page
    assert c_page.target_spin.value() == 11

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
    assert sync_called == []

    window.close()
