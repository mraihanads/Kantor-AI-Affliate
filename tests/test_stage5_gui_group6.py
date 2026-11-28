"""Automated tests for Phase B Kelompok 6: Google Integration Page (Credentials, OAuth, Validation, Config, Disconnect)."""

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
from database.db import ProductDatabase, ProductRecord
from integrations.google_auth import GoogleAuthStatus
from integrations.google_drive import DriveFolderInfo, DriveUploadResult
from integrations.google_sheets import SheetsAppendResult, SpreadsheetInfo
from tests.test_stage3_product_collector import _MockOfferCard, _MockProductOfferPage
from utils.exceptions import DriveUploadError, GoogleAuthError, SheetsWriteError

FAKE_CLIENT_SECRET = "GOCSPX-FAKE_SECRET_DO_NOT_DISPLAY_999"
FAKE_ACCESS_TOKEN = "ya29.FAKE_ACCESS_TOKEN_DO_NOT_DISPLAY_888"
FAKE_REFRESH_TOKEN = "1//FAKE_REFRESH_TOKEN_DO_NOT_DISPLAY_777"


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


def _write_oauth_credentials(
    path: Path,
    client_id: str = "123456-desktop.apps.googleusercontent.com",
    secret: str = FAKE_CLIENT_SECRET,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "installed": {
            "client_id": client_id,
            "project_id": "shopee-collector-test",
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "client_secret": secret,
            "redirect_uris": ["http://localhost"],
        }
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _write_fake_token_file(
    token_path: Path,
    *,
    expired: bool = False,
    with_refresh: bool = True,
) -> Path:
    token_path.parent.mkdir(parents=True, exist_ok=True)
    expiry = "2020-01-01T00:00:00Z" if expired else "2099-01-01T00:00:00Z"
    payload: dict[str, Any] = {
        "token": FAKE_ACCESS_TOKEN,
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "123456-desktop.apps.googleusercontent.com",
        "client_secret": FAKE_CLIENT_SECRET,
        "scopes": [
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive",
        ],
        "expiry": expiry,
    }
    if with_refresh:
        payload["refresh_token"] = FAKE_REFRESH_TOKEN
    token_path.write_text(json.dumps(payload), encoding="utf-8")
    return token_path


def _collect_all_google_page_text(page: Any) -> str:
    fields = [
        page.connection_badge.text(),
        page.overall_status_value.text(),
        page.credential_status_value.text(),
        page.oauth_status_value.text(),
        page.drive_status_value.text(),
        page.sheets_status_value.text(),
        page.last_validation_value.text(),
        page.last_sync_value.text(),
        page.detail_note_value.text(),
        page.spreadsheet_status_badge.text(),
        page.drive_folder_status_badge.text(),
        page.feedback_label.text(),
        page.activity_log_text,
    ]
    return "\n".join(fields)


def test_google_page_init_missing_and_credential_import_with_overwrite_confirmation(
    tmp_path: Path,
) -> None:
    """Verify page init, missing credentials state, invalid file rejection, valid import, overwrite confirmation, and secret protection."""
    app = _get_qapp()
    picked = {"path": ""}
    confirm_titles: list[str] = []
    confirm_reply = {"ok": True}

    def _confirm(title: str, _msg: str) -> bool:
        confirm_titles.append(title)
        return confirm_reply["ok"]

    window = create_main_window(user_data_dir=tmp_path / "GoogleImportData")
    page = window.google_page
    page._file_picker = lambda: picked["path"]
    page._confirm_fn = _confirm

    window.show()
    window.navigate_to("google")
    app.processEvents()

    # 1. Initial missing credentials state
    assert window.current_page_key == "google"
    assert page.connection_badge.text() == "Credentials Missing"
    assert page.credential_status_value.text() == "Credentials Missing"
    assert page.oauth_status_value.text() == "Credentials Missing"
    assert page.spreadsheet_status_badge.text() == "Not Configured"

    # Connect & Disconnect must refuse cleanly without opening browser or thread
    assert page.connect_google() is False
    assert page.is_busy is False
    assert page.disconnect_google() is False

    # 2. Reject invalid files BEFORE writing or prompting confirmation
    # 2a. Service account JSON rejected
    sa_file = tmp_path / "service_account.json"
    sa_file.write_text(json.dumps({"type": "service_account", "project_id": "x"}), encoding="utf-8")
    picked["path"] = str(sa_file)
    assert page.import_credentials() is False
    assert "Service Account" in page.feedback_label.text()
    assert window.google_service.has_credentials_file() is False

    # 2b. Non-JSON extension rejected
    txt_file = tmp_path / "creds.txt"
    txt_file.write_text("{}", encoding="utf-8")
    picked["path"] = str(txt_file)
    assert page.import_credentials() is False
    assert window.google_service.has_credentials_file() is False

    # 2c. External URL rejected
    picked["path"] = "https://evil.example.com/google_credentials.json"
    assert page.import_credentials() is False
    assert confirm_titles == []

    # 3. Valid credential import (first time -> no replacement confirmation)
    cred_1 = _write_oauth_credentials(tmp_path / "client_one.json", client_id="client-1.apps.googleusercontent.com")
    picked["path"] = str(cred_1)
    assert page.import_credentials() is True
    assert confirm_titles == []
    assert window.google_service.has_credentials_file() is True
    assert "Valid OAuth Desktop" in page.credential_status_value.text()
    assert page.connection_badge.text() == "Not Connected"
    assert "Not Connected" in window.dashboard_page.google_status_card.badge_label.text()

    # 4. Replacement confirmation: Cancel preserves original bytes
    dest_cred = window.config_service.get_config().google_credentials_path
    orig_bytes = dest_cred.read_bytes()
    cred_2 = _write_oauth_credentials(
        tmp_path / "client_two.json",
        client_id="client-2.apps.googleusercontent.com",
        secret="GOCSPX-SECOND_SECRET_555",
    )
    picked["path"] = str(cred_2)
    confirm_reply["ok"] = False
    assert page.import_credentials() is False
    assert confirm_titles == ["Ganti Credentials Google?"]
    assert dest_cred.read_bytes() == orig_bytes

    # 5. Replacement confirmation: Confirm replaces file safely
    confirm_reply["ok"] = True
    assert page.import_credentials() is True
    assert dest_cred.read_bytes() != orig_bytes

    # Zero raw JSON / client_secret exposure anywhere in UI or logs
    all_ui_text = _collect_all_google_page_text(page)
    assert FAKE_CLIENT_SECRET not in all_ui_text
    assert "GOCSPX-SECOND_SECRET_555" not in all_ui_text
    assert "SECOND_SECRET_555" not in all_ui_text

    window.close()


def test_oauth_connect_success_cancel_timeout_and_async_validation(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify async OAuth Connect (success/cancel/timeout) and granular Drive & Sheets Validation."""
    app = _get_qapp()
    window = create_main_window(user_data_dir=tmp_path / "GoogleOAuthValidateData")
    page = window.google_page
    page._oauth_open_browser = False

    # Import valid credentials and configure Spreadsheet + Drive Folder IDs
    cred_file = _write_oauth_credentials(tmp_path / "valid_creds.json")
    window.google_service.import_credentials_file(cred_file)
    window.google_service.configure_spreadsheet("1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms")
    window.google_service.configure_drive_folder("1FolderAbCdEfGhIjKlMnOpQrStUvWx")

    window.show()
    window.navigate_to("google")
    app.processEvents()

    gate = threading.Event()
    worker_tids: list[int] = []
    connect_mode = {"mode": "cancel"}
    token_path = window.config_service.get_config().google_token_path

    def _mock_connect_interactive(*_a: Any, **_kw: Any) -> GoogleAuthStatus:
        worker_tids.append(threading.get_ident())
        gate.wait(timeout=5.0)
        mode = connect_mode["mode"]
        if mode == "cancel":
            raise GoogleAuthError("Autentikasi OAuth Google dibatalkan.")
        if mode == "timeout":
            try:
                raise TimeoutError("OAuth local server timed out")
            except TimeoutError as exc:
                raise GoogleAuthError(
                    "Waktu tunggu login OAuth Google habis sebelum persetujuan diberikan."
                ) from exc
        # Success: write valid token and return real status
        _write_fake_token_file(token_path, expired=False)
        return window.google_service.manager.auth_manager.get_status(attempt_refresh=False)

    monkeypatch.setattr(
        window.google_service.manager.auth_manager,
        "connect_interactive",
        _mock_connect_interactive,
    )

    # 1. OAuth Cancellation (does NOT mark connected merely because OAuth started!)
    gate.clear()
    connect_mode["mode"] = "cancel"
    assert page.connect_google() is True
    assert page.connection_badge.text() == "Connecting..."
    assert page.is_busy is True
    assert page.connect_google() is False  # Blocks duplicate OAuth browser launches!
    app.processEvents()
    gate.set()
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)
    assert page.connection_badge.text() == "Not Connected"
    assert "dibatalkan" in page.feedback_label.text().lower()
    assert worker_tids[-1] != threading.get_ident()

    # 2. OAuth Timeout
    gate.clear()
    connect_mode["mode"] = "timeout"
    assert page.connect_google() is True
    gate.set()
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)
    assert page.connection_badge.text() == "Timeout"

    # 3. OAuth Success -> Connected + Dashboard & Header refreshed
    gate.clear()
    connect_mode["mode"] = "success"
    assert page.connect_google() is True
    gate.set()
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)
    assert page.connection_badge.text() == "Connected"
    assert window.google_pill.text() == "Google: Connected"
    assert "Connected" in window.dashboard_page.google_status_card.badge_label.text()

    # 4. Async Read-Only Validation: Success across OAuth, Drive, and Sheets
    drive_outcome: dict[str, Any] = {"mode": "ok"}
    sheets_outcome: dict[str, Any] = {"mode": "ok"}

    def _mock_drive_test(_folder_id: str) -> DriveFolderInfo:
        if drive_outcome["mode"] == "fail":
            raise DriveUploadError("Folder tidak dapat diakses Bearer " + FAKE_ACCESS_TOKEN)
        if drive_outcome["mode"] == "timeout":
            raise TimeoutError("Drive API request timed out")
        return DriveFolderInfo(folder_id=_folder_id, name="Shopee Collector Images")

    def _mock_sheets_test(_sheet_id: str) -> SpreadsheetInfo:
        if sheets_outcome["mode"] == "fail":
            raise SheetsWriteError("Spreadsheet 403 Forbidden")
        if sheets_outcome["mode"] == "unknown":
            raise RuntimeError("Unexpected crash " + FAKE_CLIENT_SECRET)
        return SpreadsheetInfo(
            spreadsheet_id=_sheet_id,
            title="Shopee Affiliate Product Collector",
            primary_sheet_name="Sheet1",
        )

    monkeypatch.setattr(window.google_service.manager.drive_client, "test_connection", _mock_drive_test)
    monkeypatch.setattr(window.google_service.manager.sheets_client, "test_connection", _mock_sheets_test)

    assert page.validate_connection() is True
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)
    assert page.connection_badge.text() == "Connected"
    assert page.oauth_status_value.text() == "Connected"
    assert "Shopee Collector Images" in page.drive_status_value.text()
    assert "Shopee Affiliate Product Collector" in page.sheets_status_value.text()
    assert page.last_validation_value.text() != "-"

    # 5. Validation Failure (Drive fails while Sheets succeeds)
    drive_outcome["mode"] = "fail"
    assert page.validate_connection() is True
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)
    assert page.connection_badge.text() == "Validation Failed"
    assert page.drive_status_value.text() == "Validation Failed"
    assert "Connected" in page.sheets_status_value.text()

    # 6. Validation Timeout
    drive_outcome["mode"] = "timeout"
    assert page.validate_connection() is True
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)
    assert page.connection_badge.text() == "Timeout"
    assert page.drive_status_value.text() == "Timeout"

    # 7. Validation Unknown Error + Secret Sanitization
    drive_outcome["mode"] = "ok"
    sheets_outcome["mode"] = "unknown"
    assert page.validate_connection() is True
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)
    assert page.connection_badge.text() == "Unknown Error"
    assert page.sheets_status_value.text() == "Unknown Error"

    # 8. Authentication Expired (expired token with no refresh_token)
    _write_fake_token_file(token_path, expired=True, with_refresh=False)
    assert page.validate_connection() is True
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)
    assert page.connection_badge.text() == "Authentication Expired"
    assert page.oauth_status_value.text() == "Authentication Expired"

    ui_dump = _collect_all_google_page_text(page)
    assert FAKE_ACCESS_TOKEN not in ui_dump
    assert FAKE_REFRESH_TOKEN not in ui_dump
    assert FAKE_CLIENT_SECRET not in ui_dump

    window.close()


def test_spreadsheet_configuration_disconnect_isolation_and_collector_sync(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify Spreadsheet ID validation/save/replace/clear, Disconnect isolation, and Collector integration."""
    app = _get_qapp()
    confirm_prompts: list[str] = []
    confirm_answer = {"ok": True}

    def _confirm(title: str, _text: str) -> bool:
        confirm_prompts.append(title)
        return confirm_answer["ok"]

    user_dir = tmp_path / "GoogleConfigDisconnectData"
    window = create_main_window(user_data_dir=user_dir)
    page = window.google_page
    page._confirm_fn = _confirm

    window.show()
    window.navigate_to("google")
    app.processEvents()

    # --- A. Spreadsheet ID Validation, Save, Replace Confirmation, and Clear ---
    # Invalid ID rejected
    page.spreadsheet_input.setText("short_bad_id")
    assert page.save_spreadsheet_config() is False
    assert "tidak valid" in page.feedback_label.text().lower()
    assert window.config_service.get_config().google_spreadsheet_id == ""

    # Valid full URL -> extracts clean ID and displays masked badge (NOT full URL!)
    full_sheet_url = "https://docs.google.com/spreadsheets/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms/edit#gid=0"
    page.spreadsheet_input.setText(full_sheet_url)
    assert page.save_spreadsheet_config() is True
    assert window.config_service.get_config().google_spreadsheet_id == "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms"
    assert page.spreadsheet_status_badge.text() == "Configured (1Bxi...upms)"
    assert "https://docs.google.com" not in page.spreadsheet_status_badge.text()
    assert confirm_prompts == []  # First save needs no replacement confirmation

    # Replacing existing Spreadsheet ID prompts confirmation: Cancel preserves first ID
    confirm_answer["ok"] = False
    page.spreadsheet_input.setText("1SecondSpreadsheetId9876543210AbCdEf")
    assert page.save_spreadsheet_config() is False
    assert confirm_prompts[-1] == "Ganti Target Spreadsheet?"
    assert window.config_service.get_config().google_spreadsheet_id == "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms"

    # Confirm replaces Spreadsheet ID
    confirm_answer["ok"] = True
    assert page.save_spreadsheet_config() is True
    assert window.config_service.get_config().google_spreadsheet_id == "1SecondSpreadsheetId9876543210AbCdEf"

    # Clear Spreadsheet ID: Cancel keeps it, Confirm clears it
    confirm_answer["ok"] = False
    assert page.clear_spreadsheet_config() is False
    assert window.config_service.get_config().google_spreadsheet_id != ""

    confirm_answer["ok"] = True
    assert page.clear_spreadsheet_config() is True
    assert window.config_service.get_config().google_spreadsheet_id == ""
    assert page.spreadsheet_status_badge.text() == "Not Configured"

    # Re-configure both Spreadsheet & Drive Folder for Collector integration test
    page.spreadsheet_input.setText("1SheetForCollectorSync1234567890")
    assert page.save_spreadsheet_config() is True
    page.drive_folder_input.setText("https://drive.google.com/drive/folders/1DriveFolderForSync12345")
    assert page.save_drive_folder_config() is True

    # --- B. Seed Credentials, Token, Shopee Session, Product & Screenshot, then Test Collector Sync + Disconnect ---
    cred_file = _write_oauth_credentials(tmp_path / "creds.json")
    window.google_service.import_credentials_file(cred_file)
    token_path = window.config_service.get_config().google_token_path
    _write_fake_token_file(token_path, expired=False)

    shopee_seed = tmp_path / "shopee_state.json"
    shopee_seed.write_text(
        json.dumps(
            {
                "cookies": [
                    {"name": "sid", "value": "ok", "domain": ".shopee.co.id", "path": "/"}
                ],
                "origins": [],
            }
        ),
        encoding="utf-8",
    )
    window.session_service.import_storage_state(shopee_seed)
    page.refresh_status()
    assert page.connection_badge.text() == "Connected"

    # Mock Drive upload & Sheets append during Collector run
    monkeypatch.setattr(
        window.google_service.manager.drive_client,
        "upload_screenshot",
        lambda local_path, folder_id, keyword="": DriveUploadResult(
            file_id="drv_file_01",
            file_name="tas_product_001.png",
            web_view_link="https://drive.google.com/file/d/drv_file_01/view",
        ),
    )
    monkeypatch.setattr(
        window.google_service.manager.sheets_client,
        "ensure_headers_and_load_existing",
        lambda spreadsheet_id, sheet_name=None: ("Sheet1", set(), {}),
    )
    monkeypatch.setattr(
        window.google_service.manager.sheets_client,
        "append_or_repair_row",
        lambda **_kw: SheetsAppendResult(written=True, duplicate_skipped=False, updated_range="Sheet1!A2:F2"),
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
                        "Tas Ransel Kanvas Premium",
                        shop_id=33,
                        item_id=7701,
                        short_link="https://s.shopee.co.id/tasSync7701",
                    )
                ]
            )

    window.collector_service._browser_session_cls = _MockBrowserSession  # type: ignore[assignment]

    # Run Collector -> Review Gate -> Auto Google Sync -> Verify Last Sync updates on GooglePage!
    window.navigate_to("collector")
    c_page = window.collector_page
    c_page.keyword_input.setText("tas")
    c_page.target_spin.setValue(1)
    assert c_page.start_collection() is True
    assert _pump_until(app, lambda: c_page.active_review_dialog is not None)
    assert c_page.active_review_dialog is not None
    c_page.active_review_dialog.approve_btn.click()
    assert _pump_until(
        app,
        lambda: c_page.state_badge.text() == "Completed" and not c_page.is_collecting,
    )

    window.navigate_to("google")
    assert not page.last_sync_value.text().startswith("-")
    assert "Pending: 0 produk" in page.last_sync_value.text()

    # --- C. Disconnect Workflow: Cancel vs Confirm & Strict Data Isolation ---
    cred_dest = window.config_service.get_config().google_credentials_path
    products_before = window.collector_service.list_products()
    assert len(products_before) == 1
    shot_resolved = window.collector_service.resolve_screenshot_path(
        products_before[0].screenshot_path
    )
    assert shot_resolved is not None and shot_resolved.exists()

    # Cancel disconnect -> token remains intact
    confirm_answer["ok"] = False
    assert page.disconnect_google() is False
    assert token_path.exists()

    # Confirm disconnect -> removes ONLY google_token.json; preserves credentials, DB, screenshots, Shopee session, config!
    confirm_answer["ok"] = True
    assert page.disconnect_google() is True
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)

    assert not token_path.exists()
    assert cred_dest.exists()  # Credentials MUST NOT be deleted on Disconnect!
    assert window.session_service.has_usable_session() is True
    assert len(window.collector_service.list_products()) == 1
    assert shot_resolved.exists()
    assert window.config_service.get_config().google_spreadsheet_id == "1SheetForCollectorSync1234567890"
    assert page.connection_badge.text() == "Not Connected"
    assert "Valid OAuth Desktop" in page.credential_status_value.text()

    # Theme toggle Dark/Light & clean window teardown
    window.toggle_theme()
    assert window.theme_manager.mode == "light"
    window.toggle_theme()
    assert window.theme_manager.mode == "dark"

    for nav_key in ("dashboard", "collector", "products", "session", "google", "settings"):
        window.navigate_to(nav_key)
        app.processEvents()

    window.close()
    assert page._thread is None
