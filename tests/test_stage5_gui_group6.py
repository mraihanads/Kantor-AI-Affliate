"""Automated GUI tests for Redesigned 1-Click Google Integration Page (Zero-JSON, Zero-URL, Auto Setup)."""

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
from integrations.google_auth import GoogleAuthStatus
from integrations.google_drive import (
    DEFAULT_DRIVE_FOLDER_NAME,
    DRIVE_FOLDER_MIME,
    DriveFolderInfo,
    DriveUploadResult,
)
from integrations.google_sheets import (
    DEFAULT_SPREADSHEET_TITLE,
    GOOGLE_SHEETS_HEADERS,
    SheetsAppendResult,
    SpreadsheetInfo,
)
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


class _FakeOAuthCreds:
    def __init__(
        self,
        valid: bool = True,
        expired: bool = False,
        refresh_token: str | None = FAKE_REFRESH_TOKEN,
    ) -> None:
        self.valid = valid
        self.expired = expired
        self.refresh_token = refresh_token
        self.token = FAKE_ACCESS_TOKEN

    def to_json(self) -> str:
        return json.dumps(
            {
                "token": self.token,
                "refresh_token": self.refresh_token,
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "123456-desktop.apps.googleusercontent.com",
                "client_secret": FAKE_CLIENT_SECRET,
                "scopes": [
                    "https://www.googleapis.com/auth/drive.file",
                    "https://www.googleapis.com/auth/spreadsheets",
                ],
                "expiry": "2020-01-01T00:00:00Z" if self.expired else "2099-01-01T00:00:00Z",
            }
        )


def _collect_visible_google_ui_text(page: Any) -> str:
    fields = [
        page.connection_badge.text(),
        page.disconnected_desc_label.text(),
        page.inc_login_badge.text(),
        page.inc_drive_badge.text(),
        page.inc_sheets_badge.text(),
        page.setup_error_label.text(),
        page.drive_folder_name_label.text(),
        page.spreadsheet_name_label.text(),
        page.drive_ready_badge.text(),
        page.sheets_ready_badge.text(),
        page.sync_summary_label.text(),
        page.feedback_label.text(),
    ]
    return "\n".join(fields)


def test_google_page_disconnected_partial_setup_and_ready_states(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify all 3 GooglePage UI states, 1-click Login Google, partial-setup recovery, and zero secret/ID leaks."""
    app = _get_qapp()
    user_dir = tmp_path / "GoogleThreeStatesData"
    window = create_main_window(user_data_dir=user_dir)
    window.config_service.set_oauth_client_config(
        client_id="123456-desktop.apps.googleusercontent.com"
    )
    page = window.google_page
    page._oauth_open_browser = False

    window.show()
    window.navigate_to("google")
    app.processEvents()

    # 1. STATE 1: Disconnected ('Google Belum Terhubung', only 'Login Google' shown, no JSON/URL inputs)
    assert page.ui_state == "disconnected"
    assert page.disconnected_frame.isVisible() is True
    assert page.setup_incomplete_frame.isVisible() is False
    assert page.ready_frame.isVisible() is False
    assert "Belum Terhubung" in page.connection_badge.text()
    assert page.connect_btn.text() == "Login Google"
    assert not hasattr(page, "import_cred_btn")
    assert not hasattr(page, "spreadsheet_input")
    assert not hasattr(page, "drive_folder_input")

    # 2. Simulate OAuth succeeding, Drive setup succeeding, and Spreadsheet setup failing first -> STATE 2!
    auth_mgr = window.google_service.manager.auth_manager
    drive_client = window.google_service.manager.drive_client
    sheets_client = window.google_service.manager.sheets_client

    scenario = {"oauth": "cancel", "sheets_fail": True}
    gate = threading.Event()
    auto_folder_id = "1AutoDriveFolderIdAbcDefGhiJkl"
    auto_sheet_id = "1AutoSpreadsheetId9876543210XyZ"

    def _fake_connect_interactive(**_kw: Any) -> GoogleAuthStatus:
        gate.wait(timeout=5.0)
        if scenario["oauth"] == "cancel":
            raise GoogleAuthError("Autentikasi OAuth Google dibatalkan.")
        if scenario["oauth"] == "timeout":
            raise TimeoutError("OAuth browser login timed out")
        auth_mgr._save_token_securely(_FakeOAuthCreds(valid=True, expired=False))
        return auth_mgr.get_status(attempt_refresh=False)

    monkeypatch.setattr(auth_mgr, "connect_interactive", _fake_connect_interactive)
    monkeypatch.setattr(
        drive_client,
        "ensure_app_folder",
        lambda **_kw: DriveFolderInfo(
            folder_id=auto_folder_id,
            name=DEFAULT_DRIVE_FOLDER_NAME,
            created=True,
        ),
    )

    def _fake_ensure_sheets(**_kw: Any) -> SpreadsheetInfo:
        if scenario["sheets_fail"]:
            raise SheetsWriteError("Quota sementara habis Bearer " + FAKE_ACCESS_TOKEN)
        return SpreadsheetInfo(
            spreadsheet_id=auto_sheet_id,
            title=DEFAULT_SPREADSHEET_TITLE,
            primary_sheet_name="Sheet1",
            created=True,
        )

    monkeypatch.setattr(sheets_client, "ensure_app_spreadsheet", _fake_ensure_sheets)

    # 2a. User cancels OAuth -> stays in STATE 1 cleanly
    gate.clear()
    scenario["oauth"] = "cancel"
    assert page.connect_google() is True
    assert page.is_busy is True
    assert page.connect_google() is False  # Blocks duplicate clicks while busy
    gate.set()
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)
    assert page.ui_state == "disconnected"
    assert "dibatalkan" in page.feedback_label.text().lower()

    # 2b. OAuth timeout -> stays in STATE 1 cleanly
    gate.clear()
    scenario["oauth"] = "timeout"
    assert page.connect_google() is True
    gate.set()
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)
    assert page.ui_state == "disconnected"
    assert "habis" in page.feedback_label.text().lower()

    # 2c. OAuth succeeds + Drive ready + Sheets fails -> enters STATE 2 ('setup_incomplete')!
    gate.clear()
    scenario["oauth"] = "ok"
    scenario["sheets_fail"] = True
    assert page.connect_google() is True
    gate.set()
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)

    assert page.ui_state == "setup_incomplete"
    assert page.setup_incomplete_frame.isVisible() is True
    assert page.disconnected_frame.isVisible() is False
    assert page.ready_frame.isVisible() is False
    assert "Siap" in page.inc_drive_badge.text()
    assert "Gagal" in page.inc_sheets_badge.text()
    assert page.setup_error_label.isVisible() is True
    assert "Selesaikan Setup" in window.dashboard_page.google_status_card.badge_label.text()
    # Drive folder ID was already saved so it won't be recreated!
    assert window.config_service.get_config().google_drive_folder_id == auto_folder_id
    assert window.config_service.get_config().google_spreadsheet_id == ""

    # 3. Click 'Selesaikan Setup' once Sheets API recovers -> transitions to STATE 3 ('ready')!
    scenario["sheets_fail"] = False
    page.complete_setup_btn.click()
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)

    assert page.ui_state == "ready"
    assert page.ready_frame.isVisible() is True
    assert page.setup_incomplete_frame.isVisible() is False
    assert "Google Connected" in page.connection_badge.text()
    assert "Google Drive Ready" in page.drive_ready_badge.text()
    assert "Google Sheets Ready" in page.sheets_ready_badge.text()
    assert page.drive_folder_name_label.text() == DEFAULT_DRIVE_FOLDER_NAME
    assert page.spreadsheet_name_label.text() == DEFAULT_SPREADSHEET_TITLE
    assert "Terhubung" in window.dashboard_page.google_status_card.badge_label.text()

    # Zero raw IDs, tokens, or secrets shown anywhere in visible UI!
    ui_dump = _collect_visible_google_ui_text(page)
    assert FAKE_ACCESS_TOKEN not in ui_dump
    assert FAKE_REFRESH_TOKEN not in ui_dump
    assert FAKE_CLIENT_SECRET not in ui_dump
    assert auto_folder_id not in ui_dump
    assert auto_sheet_id not in ui_dump

    window.close()


def test_google_page_validate_collector_sync_retry_and_disconnect_isolation(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    """Verify Cek Koneksi, Collector auto-sync, Sinkronkan Produk Tertunda, and Putuskan Akun Google."""
    app = _get_qapp()
    confirm_answer = {"ok": True}
    user_dir = tmp_path / "GoogleReadySyncDisconnect"
    window = create_main_window(user_data_dir=user_dir)
    window.config_service.set_oauth_client_config(
        client_id="123456-desktop.apps.googleusercontent.com"
    )
    page = window.google_page
    page._confirm_fn = lambda _t, _m: confirm_answer["ok"]
    page._oauth_open_browser = False

    auth_mgr = window.google_service.manager.auth_manager
    drive_client = window.google_service.manager.drive_client
    sheets_client = window.google_service.manager.sheets_client

    folder_id = "1AutoFolderSyncTest999888777"
    sheet_id = "1AutoSheetSyncTest999888777666"

    monkeypatch.setattr(
        auth_mgr,
        "connect_interactive",
        lambda **_kw: (
            auth_mgr._save_token_securely(_FakeOAuthCreds(valid=True)),
            auth_mgr.get_status(attempt_refresh=False),
        )[1],
    )
    monkeypatch.setattr(
        drive_client,
        "ensure_app_folder",
        lambda **_kw: DriveFolderInfo(folder_id=folder_id, name=DEFAULT_DRIVE_FOLDER_NAME, created=True),
    )
    monkeypatch.setattr(
        sheets_client,
        "ensure_app_spreadsheet",
        lambda **_kw: SpreadsheetInfo(
            spreadsheet_id=sheet_id,
            title=DEFAULT_SPREADSHEET_TITLE,
            primary_sheet_name="Sheet1",
            created=True,
        ),
    )
    monkeypatch.setattr(
        drive_client,
        "test_connection",
        lambda fid: DriveFolderInfo(folder_id=fid, name=DEFAULT_DRIVE_FOLDER_NAME),
    )
    monkeypatch.setattr(
        sheets_client,
        "test_connection",
        lambda sid: SpreadsheetInfo(
            spreadsheet_id=sid,
            title=DEFAULT_SPREADSHEET_TITLE,
            primary_sheet_name="Sheet1",
        ),
    )
    monkeypatch.setattr(auth_mgr, "get_valid_credentials", lambda: _FakeOAuthCreds(valid=True))

    window.show()
    window.navigate_to("google")
    app.processEvents()

    # 1. 1-Click Login Google -> Auto Setup Ready
    page.connect_btn.click()
    assert _pump_until(app, lambda: not page.is_busy and page.ui_state == "ready")

    # 2. Cek Koneksi succeeds
    page.validate_btn.click()
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)
    assert "Google Connected" in page.connection_badge.text()

    # 3. Seed Shopee session & run Collector -> Auto Syncs to auto-created Drive & Spreadsheet!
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

    monkeypatch.setattr(
        drive_client,
        "upload_screenshot",
        lambda local_path, folder_id, keyword="": DriveUploadResult(
            file_id="drv_file_01",
            file_name="tas_product_001.png",
            web_view_link="https://drive.google.com/file/d/drv_file_01/view",
        ),
    )
    monkeypatch.setattr(
        sheets_client,
        "ensure_headers_and_load_existing",
        lambda spreadsheet_id, sheet_name=None: ("Sheet1", set(), {}),
    )
    monkeypatch.setattr(
        sheets_client,
        "append_or_repair_row",
        lambda **_kw: SheetsAppendResult(
            written=True,
            duplicate_skipped=False,
            updated_range="Sheet1!A2:F2",
        ),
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
    assert "Produk tertunda: 0" in page.sync_summary_label.text()

    # 4. Putuskan Akun Google: Cancel keeps encrypted token; Confirm wipes token & preserves local DB/screenshots!
    token_path = window.config_service.get_config().google_token_path
    assert token_path.exists()
    raw_token_bytes = token_path.read_bytes()
    assert raw_token_bytes.startswith(b"SAC_DPAPI_V1:")
    assert FAKE_ACCESS_TOKEN.encode("utf-8") not in raw_token_bytes

    confirm_answer["ok"] = False
    assert page.disconnect_google() is False
    assert token_path.exists()

    confirm_answer["ok"] = True
    assert page.disconnect_google() is True
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)

    assert not token_path.exists()
    assert page.ui_state == "disconnected"
    assert len(window.collector_service.list_products()) == 1

    window.close()
    assert page._thread is None
