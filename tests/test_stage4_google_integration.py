"""Automated mock tests for Stage 4 Google OAuth, Drive API, Sheets API, retry, and security."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import main as main_module
from browser.session_manager import SessionManager
from config import AppConfig, upsert_env_variable
from database.db import ProductDatabase, ProductRecord
from integrations.google_auth import GoogleAuthManager, sanitize_google_error
from integrations.google_drive import (
    GoogleDriveClient,
    assert_safe_screenshot_for_drive_upload,
)
from integrations.google_manager import GoogleIntegrationManager
from integrations.google_sheets import (
    GOOGLE_SHEETS_HEADERS,
    GoogleSheetsClient,
    SheetProductRow,
)
from tests.test_stage3_screenshot_manager import SAMPLE_VALID_PNG
from utils.cli import format_google_integration_status
from utils.exceptions import (
    DriveUploadError,
    GoogleAuthError,
    SessionSecurityError,
    SheetsWriteError,
)
from utils.logger import setup_logger

SECRET_CLIENT_VAL = "GOCSPX-TOP_SECRET_CLIENT_999"
SECRET_ACCESS_TOKEN = "ya29.a0AfH6SM_SUPER_SECRET_ACCESS_TOKEN_888"
SECRET_REFRESH_TOKEN = "1//0g_SUPER_SECRET_REFRESH_TOKEN_777"


class _FakeExecutable:
    def __init__(self, fn: Any) -> None:
        self._fn = fn

    def execute(self) -> Any:
        return self._fn()


class _FakeDriveFilesResource:
    def __init__(self, state: "_MockDriveService") -> None:
        self._state = state

    def get(self, fileId: str, **_kwargs: Any) -> _FakeExecutable:
        def _run() -> dict[str, Any]:
            if self._state.fail_get:
                raise RuntimeError(f"Drive get error Bearer {SECRET_ACCESS_TOKEN}")
            return {
                "id": fileId,
                "name": self._state.folder_name,
                "mimeType": self._state.folder_mime,
                "trashed": self._state.trashed,
            }

        return _FakeExecutable(_run)

    def list(self, q: str, **_kwargs: Any) -> _FakeExecutable:
        def _run() -> dict[str, Any]:
            matched = [
                {"id": fid, "name": name}
                for fid, name in self._state.uploaded_files.items()
                if f"name = '{name}'" in q
            ]
            return {"files": matched}

        return _FakeExecutable(_run)

    def create(self, body: dict[str, Any], media_body: Any = None, **_kwargs: Any) -> _FakeExecutable:
        def _run() -> dict[str, Any]:
            if self._state.fail_upload:
                raise RuntimeError(f"Upload network error token={SECRET_ACCESS_TOKEN}")
            assert media_body is not None
            self._state.counter += 1
            new_id = f"drive_file_{self._state.counter}"
            name = str(body["name"])
            self._state.uploaded_files[new_id] = name
            return {
                "id": new_id,
                "name": name,
                "webViewLink": f"https://drive.google.com/file/d/{new_id}/view",
            }

        return _FakeExecutable(_run)


class _MockDriveService:
    def __init__(
        self,
        folder_name: str = "Shopee Collector Images",
        folder_mime: str = "application/vnd.google-apps.folder",
        trashed: bool = False,
        fail_get: bool = False,
        fail_upload: bool = False,
    ) -> None:
        self.folder_name = folder_name
        self.folder_mime = folder_mime
        self.trashed = trashed
        self.fail_get = fail_get
        self.fail_upload = fail_upload
        self.counter = 100
        self.uploaded_files: dict[str, str] = {}

    def files(self) -> _FakeDriveFilesResource:
        return _FakeDriveFilesResource(self)


class _FakeSheetsValuesResource:
    def __init__(self, state: "_MockSheetsService") -> None:
        self._state = state

    def get(self, spreadsheetId: str, range: str, **_kwargs: Any) -> _FakeExecutable:
        def _run() -> dict[str, Any]:
            assert spreadsheetId
            assert range
            if self._state.fail_read:
                raise RuntimeError("Sheets read quota exceeded")
            return {"values": [list(r) for r in self._state.rows]}

        return _FakeExecutable(_run)

    def update(
        self,
        spreadsheetId: str,
        range: str,
        body: dict[str, Any],
        **_kwargs: Any,
    ) -> _FakeExecutable:
        def _run() -> dict[str, Any]:
            assert spreadsheetId
            if self._state.fail_write:
                raise RuntimeError("Sheets update failed")
            vals = body["values"][0]
            if range.endswith("!A1:F1"):
                if self._state.rows:
                    self._state.rows[0] = list(vals)
                else:
                    self._state.rows.append(list(vals))
            else:
                # Repair update on D<row>:F<row>
                row_str = range.split("!D")[1].split(":")[0]
                idx = int(row_str) - 1
                while len(self._state.rows[idx]) < 6:
                    self._state.rows[idx].append("")
                self._state.rows[idx][3] = vals[0]
                self._state.rows[idx][4] = vals[1]
                self._state.rows[idx][5] = vals[2]
            return {"updatedRange": range}

        return _FakeExecutable(_run)

    def append(
        self,
        spreadsheetId: str,
        range: str,
        body: dict[str, Any],
        **_kwargs: Any,
    ) -> _FakeExecutable:
        def _run() -> dict[str, Any]:
            assert spreadsheetId
            if self._state.fail_write:
                raise RuntimeError(f"Sheets append failed Bearer {SECRET_ACCESS_TOKEN}")
            new_row = list(body["values"][0])
            self._state.rows.append(new_row)
            row_idx = len(self._state.rows)
            return {"updates": {"updatedRange": f"'Sheet1'!A{row_idx}:F{row_idx}"}}

        return _FakeExecutable(_run)


class _FakeSpreadsheetsResource:
    def __init__(self, state: "_MockSheetsService") -> None:
        self._state = state

    def get(self, spreadsheetId: str, **_kwargs: Any) -> _FakeExecutable:
        def _run() -> dict[str, Any]:
            if self._state.fail_get:
                raise RuntimeError("Spreadsheet 404 or forbidden")
            return {
                "spreadsheetId": spreadsheetId,
                "properties": {"title": self._state.doc_title},
                "sheets": [{"properties": {"title": self._state.tab_title}}],
            }

        return _FakeExecutable(_run)

    def values(self) -> _FakeSheetsValuesResource:
        return _FakeSheetsValuesResource(self._state)


class _MockSheetsService:
    def __init__(
        self,
        doc_title: str = "Shopee Affiliate Product Collector",
        tab_title: str = "Sheet1",
        initial_rows: list[list[str]] | None = None,
        fail_get: bool = False,
        fail_read: bool = False,
        fail_write: bool = False,
    ) -> None:
        self.doc_title = doc_title
        self.tab_title = tab_title
        self.rows: list[list[str]] = [list(r) for r in (initial_rows or [])]
        self.fail_get = fail_get
        self.fail_read = fail_read
        self.fail_write = fail_write

    def spreadsheets(self) -> _FakeSpreadsheetsResource:
        return _FakeSpreadsheetsResource(self)


class _FakeCredentials:
    def __init__(
        self,
        valid: bool = True,
        expired: bool = False,
        refresh_token: str | None = SECRET_REFRESH_TOKEN,
        fail_refresh: bool = False,
    ) -> None:
        self.valid = valid
        self.expired = expired
        self.refresh_token = refresh_token
        self.token = SECRET_ACCESS_TOKEN
        self._fail_refresh = fail_refresh
        self.refreshed_count = 0

    def refresh(self, _request: Any) -> None:
        if self._fail_refresh:
            raise RuntimeError(f"invalid_grant for {SECRET_REFRESH_TOKEN}")
        self.refreshed_count += 1
        self.valid = True
        self.expired = False

    def to_json(self) -> str:
        return json.dumps(
            {
                "token": self.token,
                "refresh_token": self.refresh_token,
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "12345.apps.googleusercontent.com",
                "client_secret": SECRET_CLIENT_VAL,
                "scopes": [
                    "https://www.googleapis.com/auth/spreadsheets",
                    "https://www.googleapis.com/auth/drive",
                ],
                "expiry": "2099-12-31T23:59:59Z",
            }
        )


def _write_valid_oauth_credentials(cred_path: Path) -> None:
    cred_path.parent.mkdir(parents=True, exist_ok=True)
    cred_path.write_text(
        json.dumps(
            {
                "installed": {
                    "client_id": "1234567890-abc.apps.googleusercontent.com",
                    "project_id": "shopee-collector",
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "client_secret": SECRET_CLIENT_VAL,
                    "redirect_uris": ["http://localhost"],
                }
            }
        ),
        encoding="utf-8",
    )


def _make_stage4_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    drive_service: _MockDriveService | None = None,
    sheets_service: _MockSheetsService | None = None,
) -> tuple[
    AppConfig,
    ProductDatabase,
    GoogleAuthManager,
    GoogleDriveClient,
    GoogleSheetsClient,
    GoogleIntegrationManager,
    _MockDriveService,
    _MockSheetsService,
]:
    cred_path = tmp_path / "credentials" / "google_credentials.json"
    token_path = tmp_path / "credentials" / "google_token.json"
    _write_valid_oauth_credentials(cred_path)

    monkeypatch.setenv("GOOGLE_CREDENTIALS_PATH", str(cred_path))
    monkeypatch.setenv("GOOGLE_TOKEN_PATH", str(token_path))
    monkeypatch.setenv("GOOGLE_SPREADSHEET_ID", "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms")
    monkeypatch.setenv("GOOGLE_DRIVE_FOLDER_ID", "1a2B3c4D5e6F7g8H9i0JkLmNoPqRsTuVw")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "collector.db"))
    monkeypatch.setenv("SCREENSHOT_DIR", str(tmp_path / "output" / "screenshots"))
    monkeypatch.setenv("SESSION_DIR", str(tmp_path / "session"))
    monkeypatch.setenv("LOG_FILE", str(tmp_path / "logs" / "stage4.log"))

    cfg = AppConfig.from_env(base_dir=tmp_path)
    cfg.validate()
    logger = setup_logger(cfg.log_file, level="INFO", logger_name="test_s4", console_output=False)
    db = ProductDatabase(cfg.db_path)

    auth_mgr = GoogleAuthManager(cred_path, token_path, logger)
    fake_creds = _FakeCredentials(valid=True, expired=False)
    auth_mgr._save_token_securely(fake_creds)
    monkeypatch.setattr(auth_mgr, "get_valid_credentials", lambda: fake_creds)

    d_svc = drive_service or _MockDriveService()
    s_svc = sheets_service or _MockSheetsService()

    drive_client = GoogleDriveClient(
        auth_manager=auth_mgr,
        screenshot_root=cfg.screenshot_dir,
        session_dir=cfg.session_dir,
        credentials_dir=cred_path.parent,
        logger=logger,
        drive_service=d_svc,
    )
    sheets_client = GoogleSheetsClient(
        auth_manager=auth_mgr,
        logger=logger,
        sheets_service=s_svc,
    )
    manager = GoogleIntegrationManager(
        config=cfg,
        db=db,
        logger=logger,
        auth_manager=auth_mgr,
        drive_client=drive_client,
        sheets_client=sheets_client,
    )
    return cfg, db, auth_mgr, drive_client, sheets_client, manager, d_svc, s_svc


def test_oauth_initialization_validation_and_token_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logger = setup_logger(
        tmp_path / "logs" / "oauth.log",
        level="INFO",
        logger_name="test_oauth",
        console_output=False,
    )
    cred_path = tmp_path / "credentials" / "google_credentials.json"
    token_path = tmp_path / "credentials" / "google_token.json"
    auth_mgr = GoogleAuthManager(
        cred_path,
        token_path,
        logger,
        bundled_oauth_path=tmp_path / "no_bundled_oauth.json",
    )

    # 1. Missing credentials file -> clear GoogleAuthError
    with pytest.raises(GoogleAuthError):
        auth_mgr.validate_credentials_file()

    # 2. Reject API key and Service Account JSON
    cred_path.write_text(json.dumps({"api_key": "AIzaSy123"}), encoding="utf-8")
    with pytest.raises(GoogleAuthError):
        auth_mgr.validate_credentials_file()

    cred_path.write_text(json.dumps({"type": "service_account"}), encoding="utf-8")
    with pytest.raises(GoogleAuthError):
        auth_mgr.validate_credentials_file()

    # 3. Valid Desktop OAuth JSON + interactive flow mock
    _write_valid_oauth_credentials(cred_path)
    auth_mgr.validate_credentials_file()
    resolved_cfg = auth_mgr.resolve_client_config()
    assert resolved_cfg.source == "credentials_file"

    fresh_creds = _FakeCredentials(valid=True, expired=False)
    flow_calls: list[str] = []

    class _FakeInstalledFlow:
        def run_local_server(self, **_kwargs: Any) -> _FakeCredentials:
            return fresh_creds

    import google_auth_oauthlib.flow as flow_mod

    def _mock_from_secrets_file(*_a: Any, **_kw: Any) -> _FakeInstalledFlow:
        flow_calls.append("from_client_secrets_file")
        return _FakeInstalledFlow()

    def _mock_from_client_config(*_a: Any, **_kw: Any) -> _FakeInstalledFlow:
        flow_calls.append("from_client_config")
        return _FakeInstalledFlow()

    monkeypatch.setattr(
        flow_mod.InstalledAppFlow,
        "from_client_secrets_file",
        _mock_from_secrets_file,
    )
    monkeypatch.setattr(
        flow_mod.InstalledAppFlow,
        "from_client_config",
        _mock_from_client_config,
    )
    status = auth_mgr.connect_interactive(open_browser=False)
    assert flow_calls == ["from_client_secrets_file"]
    assert status.authenticated is True
    assert token_path.exists()

    # 4. Automatic token refresh when expired + refresh_token present
    expired_creds = _FakeCredentials(valid=False, expired=True)
    monkeypatch.setattr(auth_mgr, "_load_raw_token_credentials", lambda: expired_creds)
    refreshed = auth_mgr.get_valid_credentials()
    assert refreshed.valid is True
    assert expired_creds.refreshed_count == 1

    # 5. Refresh failure -> raises clean sanitized GoogleAuthError without leaking refresh token
    unrefreshable = _FakeCredentials(valid=False, expired=True, fail_refresh=True)
    monkeypatch.setattr(auth_mgr, "_load_raw_token_credentials", lambda: unrefreshable)
    with pytest.raises(GoogleAuthError) as exc_info:
        auth_mgr.get_valid_credentials()
    assert SECRET_REFRESH_TOKEN not in str(exc_info.value)


def test_drive_and_sheets_connections_upload_append_and_deduplication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, db, _auth, drive_client, sheets_client, manager, d_svc, s_svc = _make_stage4_fixture(
        tmp_path, monkeypatch
    )

    # 1. Test Drive & Sheets connections
    folder_info = drive_client.test_connection(cfg.google_drive_folder_id)
    assert folder_info.name == "Shopee Collector Images"

    sheet_info = sheets_client.test_connection(cfg.google_spreadsheet_id)
    assert sheet_info.title == "Shopee Affiliate Product Collector"

    # 2. Create two real PNG screenshots inside output/screenshots/sepatu/
    shot_dir = cfg.screenshot_dir / "sepatu"
    shot_dir.mkdir(parents=True, exist_ok=True)
    shot1 = shot_dir / "product_001.png"
    shot2 = shot_dir / "product_002.png"
    shot1.write_bytes(SAMPLE_VALID_PNG)
    shot2.write_bytes(SAMPLE_VALID_PNG)

    id1 = db.insert_product(
        ProductRecord(
            keyword="sepatu",
            product_title="Sepatu Sneakers Putih",
            affiliate_link="https://s.shopee.co.id/sneaker01",
            screenshot_path="output/screenshots/sepatu/product_001.png",
            collection_status="collected",
            link_status="verified",
        )
    )
    id2 = db.insert_product(
        ProductRecord(
            keyword="sepatu",
            product_title="Sepatu Lari Pria",
            affiliate_link="https://s.shopee.co.id/runner02",
            screenshot_path="output/screenshots/sepatu/product_002.png",
            collection_status="collected",
            link_status="verified",
        )
    )

    records = db.get_products_by_ids([id1, id2])
    sync_res = manager.sync_products(records)

    assert sync_res.drive_uploaded == 2
    assert sync_res.sheets_written == 2
    assert len(s_svc.rows) == 3  # 1 header row + 2 product rows
    assert s_svc.rows[0] == GOOGLE_SHEETS_HEADERS
    assert s_svc.rows[1][0] == "sepatu"
    assert s_svc.rows[1][2] == "https://s.shopee.co.id/sneaker01"
    assert s_svc.rows[1][3] == "https://drive.google.com/file/d/drive_file_101/view"
    assert s_svc.rows[1][5] == "completed"

    # Verify unique remote filename handling on collision in Drive
    up_again = drive_client.upload_screenshot(shot1, cfg.google_drive_folder_id, keyword="sepatu")
    assert up_again.file_name == "sepatu_product_001_2.png"

    # Verify duplicate row prevention in Google Sheets without deleting old rows
    dup_res = sheets_client.append_or_repair_row(
        cfg.google_spreadsheet_id,
        SheetProductRow(
            keyword="sepatu",
            product_title="Sepatu Sneakers Putih",
            affiliate_link="https://s.shopee.co.id/sneaker01",
            screenshot_link="https://drive.google.com/file/d/drive_file_999/view",
            collected_timestamp="2026-11-27 19:40:00",
            status="completed",
        ),
    )
    assert dup_res.written is False
    assert dup_res.duplicate_skipped is True
    assert len(s_svc.rows) == 3  # Old rows untouched!


def test_drive_failure_sheets_failure_and_safe_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    d_svc = _MockDriveService(fail_upload=True)
    s_svc = _MockSheetsService(fail_write=False)
    cfg, db, _auth, _dc, _sc, manager, d_svc, s_svc = _make_stage4_fixture(
        tmp_path, monkeypatch, drive_service=d_svc, sheets_service=s_svc
    )

    shot_dir = cfg.screenshot_dir / "jaket"
    shot_dir.mkdir(parents=True, exist_ok=True)
    shot_path = shot_dir / "product_001.png"
    shot_path.write_bytes(SAMPLE_VALID_PNG)

    pid_drive_fail = db.insert_product(
        ProductRecord(
            keyword="jaket",
            product_title="Jaket Anti Air",
            affiliate_link="https://s.shopee.co.id/jaket01",
            screenshot_path="output/screenshots/jaket/product_001.png",
            collection_status="collected",
            link_status="verified",
        )
    )

    # Case A: Drive upload fails -> NEVER fabricates screenshot URL, product remains in DB
    res1 = manager.sync_products(db.get_products_by_ids([pid_drive_fail]))
    assert res1.drive_failed == 1
    saved1 = db.get_product_by_id(pid_drive_fail)
    assert saved1 is not None
    assert saved1.screenshot_drive_link == ""  # Not fabricated!
    assert saved1.drive_status == "failed"
    assert s_svc.rows[1][3] == ""  # Empty screenshot link in Sheets
    assert s_svc.rows[1][5] == "drive_upload_failed"

    # Case B: Drive succeeds, but Sheets fails -> local product, link, and Drive URL preserved!
    d_svc.fail_upload = False
    s_svc.fail_write = True
    shot2 = shot_dir / "product_002.png"
    shot2.write_bytes(SAMPLE_VALID_PNG)
    pid_sheets_fail = db.insert_product(
        ProductRecord(
            keyword="jaket",
            product_title="Jaket Kulit",
            affiliate_link="https://s.shopee.co.id/jaket02",
            screenshot_path="output/screenshots/jaket/product_002.png",
            collection_status="collected",
            link_status="verified",
        )
    )
    res2 = manager.sync_products(db.get_products_by_ids([pid_sheets_fail]))
    assert res2.drive_uploaded == 1
    assert res2.sheets_failed == 1

    saved2 = db.get_product_by_id(pid_sheets_fail)
    assert saved2 is not None
    assert saved2.affiliate_link == "https://s.shopee.co.id/jaket02"
    assert saved2.screenshot_drive_link.startswith("https://drive.google.com/file/d/")
    assert saved2.drive_status == "uploaded"
    assert saved2.sheets_status == "failed"

    # Case C: Safe Retry when both Drive and Sheets are healthy again!
    s_svc.fail_write = False
    uploads_before_retry = len(d_svc.uploaded_files)
    retry_res = manager.retry_unsynced_products()

    assert retry_res.total_candidates == 2
    # Item 1 uploaded on retry; Item 2 reused its already-uploaded Drive file without re-uploading!
    assert retry_res.drive_uploaded == 1
    assert len(d_svc.uploaded_files) == uploads_before_retry + 1
    assert retry_res.sheets_written == 2

    repaired1 = db.get_product_by_id(pid_drive_fail)
    repaired2 = db.get_product_by_id(pid_sheets_fail)
    assert repaired1 is not None and repaired1.drive_status == "uploaded" and repaired1.sheets_status == "synced"
    assert repaired2 is not None and repaired2.drive_status == "uploaded" and repaired2.sheets_status == "synced"
    # Verify row 1 in Sheets had its Screenshot Link & Status repaired to 'completed'
    assert s_svc.rows[1][3].startswith("https://drive.google.com/file/d/")
    assert s_svc.rows[1][5] == "completed"


def test_credential_protection_upload_guard_and_zero_secret_leakage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _db, _auth, _dc, _sc, manager, _d_svc, _s_svc = _make_stage4_fixture(
        tmp_path, monkeypatch
    )

    # 1. Strictly block uploading credentials, OAuth tokens, sessions, .env, DB, or logs to Google Drive
    forbidden_targets = [
        cfg.google_credentials_path,
        cfg.google_token_path,
        cfg.session_dir / "storage_state.json",
        tmp_path / ".env",
        cfg.db_path,
        cfg.log_file,
    ]
    for target in forbidden_targets:
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_text("sensitive", encoding="utf-8")
        with pytest.raises((SessionSecurityError, DriveUploadError)):
            assert_safe_screenshot_for_drive_upload(
                file_path=target,
                screenshot_root=cfg.screenshot_dir,
                session_dir=cfg.session_dir,
                credentials_dir=cfg.google_credentials_path.parent,
            )

    # 2. Verify status report, error sanitizer, and logs NEVER leak tokens or client secrets
    report = manager.get_integration_status(verify_live_connections=True)
    status_output = format_google_integration_status(report)
    log_output = cfg.log_file.read_text(encoding="utf-8")
    sanitized_err = sanitize_google_error(
        f"Error Bearer {SECRET_ACCESS_TOKEN} secret={SECRET_CLIENT_VAL} refresh={SECRET_REFRESH_TOKEN}"
    )

    for text_blob in (status_output, log_output, sanitized_err):
        assert SECRET_CLIENT_VAL not in text_blob
        assert SECRET_ACCESS_TOKEN not in text_blob
        assert SECRET_REFRESH_TOKEN not in text_blob

    # 3. Verify .gitignore protects credentials and tokens
    gitignore_text = (Path(__file__).resolve().parents[1] / ".gitignore").read_text(
        encoding="utf-8"
    )
    assert "credentials/*" in gitignore_text
    assert "!credentials/.gitkeep" in gitignore_text
    assert "*google_token*.json" in gitignore_text

    # 4. Verify upsert_env_variable preserves existing .env keys without overwriting
    sample_env = tmp_path / ".env"
    sample_env.write_text("HEADLESS=false\nCUSTOM_KEEP=123\n", encoding="utf-8")
    upsert_env_variable(sample_env, "GOOGLE_SPREADSHEET_ID", "1SpreadsheetIdAbcDefGhiJkl")
    updated_env_text = sample_env.read_text(encoding="utf-8")
    assert "HEADLESS=false" in updated_env_text
    assert "CUSTOM_KEEP=123" in updated_env_text
    assert "GOOGLE_SPREADSHEET_ID=1SpreadsheetIdAbcDefGhiJkl" in updated_env_text


def test_google_cli_menus_configuration_and_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, db, _auth, _dc, _sc, manager, _d_svc, _s_svc = _make_stage4_fixture(
        tmp_path, monkeypatch
    )
    logger = setup_logger(cfg.log_file, level="INFO", logger_name="test_g_cli", console_output=False)
    sess_mgr = SessionManager(cfg, logger)

    # Menu sequence:
    # [4] Google Configuration -> [4] Test Sheets -> [5] Test Drive -> [6] Retry Sync -> [7] Back
    # [5] Google Integration Status -> N (skip live retest)
    # [7] Exit
    inputs = iter(["4", "4", "5", "6", "7", "5", "N", "7"])
    outputs: list[str] = []

    code = main_module.run_interactive_menu(
        config=cfg,
        db=db,
        session_manager=sess_mgr,
        logger=logger,
        google_manager=manager,
        input_fn=lambda _: next(inputs),
        output_fn=outputs.append,
    )
    assert code == 0
    full_text = "\n".join(outputs)
    assert "Shopee Affiliate Product Collector" in full_text
    assert "Shopee Collector Images" in full_text
    assert "GOOGLE INTEGRATION STATUS" in full_text
    assert SECRET_ACCESS_TOKEN not in full_text
    assert SECRET_CLIENT_VAL not in full_text
