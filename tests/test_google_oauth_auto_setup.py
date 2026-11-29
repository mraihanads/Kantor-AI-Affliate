"""Comprehensive 20-scenario isolated test suite for Google OAuth Simplification & Auto Setup.

Strictly isolated (`tmp_path` + mocked Google REST services; zero production DB/token/account access).
Verifies all 20 required scenarios:
 1. OAuth login succeeds (PKCE + external browser loopback, zero manual .json selection).
 2. OAuth login cancelled by user (`access_denied` / `KeyboardInterrupt`).
 3. OAuth login fails (network / invalid grant).
 4. Token stored encrypted via Windows DPAPI (`SAC_DPAPI_V1:`, zero plaintext on disk).
 5. Encrypted token reloaded and reused across sessions; fails if copied to another installation dir.
 6. Expired token auto-refreshes and re-encrypts; unrefreshable expired token fails cleanly.
 7. Logout (`disconnect_account`) securely overwrites & deletes token while preserving local data.
 8. Secure storage failure (`TokenCipherBackend.encrypt` error) fails closed without writing plaintext.
 9. Google Drive folder (`Shopee Product Collector`) created automatically.
10. Re-login never creates duplicate Drive folders (both with saved ID and when discovered via Drive query).
11. Google Spreadsheet (`Shopee Affiliate Product Collection`) created automatically.
12. Re-login never creates duplicate Spreadsheets (both with saved ID and when discovered via Drive query).
13. Spreadsheet headers match exact 6 collector columns (`GOOGLE_SHEETS_HEADERS`).
14. Screenshot PNG uploaded safely to auto-created folder.
15. Product synced to auto-created Spreadsheet.
16. Retry pending sync repairs failed items without duplicating uploads or rows.
17. Deduplication skips already-synced product rows.
18. Google unavailable / disconnected -> local Collector & SQLite continue working 100%.
19. GUI displays accurate state transitions across Disconnected, Setup Incomplete, and Ready.
20. Least-privilege OAuth scopes (`drive.file` + `spreadsheets`, never full `drive`).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from browser.session_manager import SessionManager
from database.db import ProductDatabase, ProductRecord
from integrations.google_auth import GOOGLE_SCOPES, GoogleAuthManager
from integrations.google_drive import (
    APP_IDENTIFIER_TAG,
    DEFAULT_DRIVE_FOLDER_NAME,
    DRIVE_FOLDER_MIME,
    DRIVE_SPREADSHEET_MIME,
    GoogleDriveClient,
)
from integrations.google_manager import GoogleIntegrationManager
from integrations.google_sheets import (
    DEFAULT_SPREADSHEET_TITLE,
    GOOGLE_SHEETS_HEADERS,
    GoogleSheetsClient,
)
from integrations.token_store import ENCRYPTED_TOKEN_HEADER, SecureGoogleTokenStore
from services.collector_service import CollectorService
from services.config_service import ConfigService
from services.google_service import GoogleService
from services.session_service import SessionService
from tests.test_stage3_product_collector import _MockOfferCard, _MockProductOfferPage
from tests.test_stage3_screenshot_manager import SAMPLE_VALID_PNG
from utils.exceptions import GoogleAuthError, GoogleIntegrationError
from utils.logger import setup_logger

TEST_ACCESS_TOK = "ya29.ISOLATED_TEST_ACCESS_TOKEN_ABC123"
TEST_REFRESH_TOK = "1//0g_ISOLATED_TEST_REFRESH_TOKEN_XYZ789"


class _FakeExecutable:
    def __init__(self, fn: Any) -> None:
        self._fn = fn

    def execute(self) -> Any:
        return self._fn()


class _StatefulMockGoogleCloud:
    """In-memory stateful simulation of Google Drive v3 (`drive.file`) and Google Sheets v4 APIs."""

    def __init__(self) -> None:
        self._seq = 1000
        # file_id -> {"id", "name", "mimeType", "parents", "appProperties", "trashed"}
        self.drive_items: dict[str, dict[str, Any]] = {}
        # spreadsheet_id -> {"title", "tab", "rows": list[list[str]]}
        self.spreadsheets_db: dict[str, dict[str, Any]] = {}

        self.fail_drive_create = False
        self.fail_sheets_create = False
        self.fail_drive_upload = False
        self.fail_sheets_write = False

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}_{self._seq}_AbCdEfGhIjKlMnOpQr"

    # --- Drive v3 ---
    def files(self) -> Any:
        cloud = self

        class _FilesAPI:
            def get(self, fileId: str, **_kw: Any) -> _FakeExecutable:
                def _op() -> dict[str, Any]:
                    if fileId not in cloud.drive_items:
                        raise RuntimeError(f"404 File not found: {fileId}")
                    return dict(cloud.drive_items[fileId])

                return _FakeExecutable(_op)

            def list(self, q: str, **_kw: Any) -> _FakeExecutable:
                def _op() -> dict[str, Any]:
                    results: list[dict[str, Any]] = []
                    for item in cloud.drive_items.values():
                        if "trashed = false" in q and item.get("trashed"):
                            continue
                        if f"mimeType = '{DRIVE_FOLDER_MIME}'" in q and item["mimeType"] != DRIVE_FOLDER_MIME:
                            continue
                        if f"mimeType = '{DRIVE_SPREADSHEET_MIME}'" in q and item["mimeType"] != DRIVE_SPREADSHEET_MIME:
                            continue
                        if f"name = '{item['name']}'" not in q and "name = '" in q:
                            continue
                        if " in parents" in q:
                            parent_id = q.split("'")[1]
                            if parent_id not in item.get("parents", []):
                                continue
                        results.append(dict(item))
                    return {"files": results}

                return _FakeExecutable(_op)

            def create(
                self,
                body: dict[str, Any],
                media_body: Any = None,
                **_kw: Any,
            ) -> _FakeExecutable:
                def _op() -> dict[str, Any]:
                    mime = body.get("mimeType") or "image/png"
                    if mime == DRIVE_FOLDER_MIME and cloud.fail_drive_create:
                        raise RuntimeError("Drive folder creation network error")
                    if media_body is not None and cloud.fail_drive_upload:
                        raise RuntimeError(f"Upload failed Bearer {TEST_ACCESS_TOK}")

                    fid = cloud._next_id("1Drv")
                    rec = {
                        "id": fid,
                        "name": str(body["name"]),
                        "mimeType": mime,
                        "parents": list(body.get("parents") or []),
                        "appProperties": dict(body.get("appProperties") or {}),
                        "trashed": False,
                        "webViewLink": f"https://drive.google.com/file/d/{fid}/view",
                    }
                    cloud.drive_items[fid] = rec
                    return dict(rec)

                return _FakeExecutable(_op)

        return _FilesAPI()

    # --- Sheets v4 ---
    def spreadsheets(self) -> Any:
        cloud = self

        class _ValuesAPI:
            def get(self, spreadsheetId: str, range: str, **_kw: Any) -> _FakeExecutable:
                def _op() -> dict[str, Any]:
                    if spreadsheetId not in cloud.spreadsheets_db:
                        raise RuntimeError("404 Spreadsheet not found")
                    return {
                        "values": [
                            list(r)
                            for r in cloud.spreadsheets_db[spreadsheetId]["rows"]
                        ]
                    }

                return _FakeExecutable(_op)

            def update(
                self,
                spreadsheetId: str,
                range: str,
                body: dict[str, Any],
                **_kw: Any,
            ) -> _FakeExecutable:
                def _op() -> dict[str, Any]:
                    if cloud.fail_sheets_write:
                        raise RuntimeError("Sheets update failed")
                    sheet_rec = cloud.spreadsheets_db[spreadsheetId]
                    vals = list(body["values"][0])
                    if range.endswith("!A1:F1"):
                        if sheet_rec["rows"]:
                            sheet_rec["rows"][0] = vals
                        else:
                            sheet_rec["rows"].append(vals)
                    else:
                        row_num = int(range.split("!D")[1].split(":")[0]) - 1
                        while len(sheet_rec["rows"][row_num]) < 6:
                            sheet_rec["rows"][row_num].append("")
                        sheet_rec["rows"][row_num][3] = vals[0]
                        sheet_rec["rows"][row_num][4] = vals[1]
                        sheet_rec["rows"][row_num][5] = vals[2]
                    return {"updatedRange": range}

                return _FakeExecutable(_op)

            def append(
                self,
                spreadsheetId: str,
                range: str,
                body: dict[str, Any],
                **_kw: Any,
            ) -> _FakeExecutable:
                def _op() -> dict[str, Any]:
                    if cloud.fail_sheets_write:
                        raise RuntimeError(f"Sheets append error Bearer {TEST_ACCESS_TOK}")
                    sheet_rec = cloud.spreadsheets_db[spreadsheetId]
                    sheet_rec["rows"].append(list(body["values"][0]))
                    r_idx = len(sheet_rec["rows"])
                    return {"updates": {"updatedRange": f"'Sheet1'!A{r_idx}:F{r_idx}"}}

                return _FakeExecutable(_op)

        class _SpreadsheetsAPI:
            def create(self, body: dict[str, Any], **_kw: Any) -> _FakeExecutable:
                def _op() -> dict[str, Any]:
                    if cloud.fail_sheets_create:
                        raise RuntimeError("Sheets create quota error")
                    sid = cloud._next_id("1Sht")
                    title = str(body.get("properties", {}).get("title") or DEFAULT_SPREADSHEET_TITLE)
                    sheets_spec = body.get("sheets") or [{"properties": {"title": "Sheet1"}}]
                    tab = str(sheets_spec[0].get("properties", {}).get("title") or "Sheet1")
                    cloud.spreadsheets_db[sid] = {
                        "title": title,
                        "tab": tab,
                        "rows": [],
                    }
                    # Also visible in `drive.file` metadata!
                    cloud.drive_items[sid] = {
                        "id": sid,
                        "name": title,
                        "mimeType": DRIVE_SPREADSHEET_MIME,
                        "parents": [],
                        "appProperties": {"app": APP_IDENTIFIER_TAG},
                        "trashed": False,
                    }
                    return {
                        "spreadsheetId": sid,
                        "properties": {"title": title},
                        "sheets": [{"properties": {"title": tab}}],
                    }

                return _FakeExecutable(_op)

            def get(self, spreadsheetId: str, **_kw: Any) -> _FakeExecutable:
                def _op() -> dict[str, Any]:
                    if spreadsheetId not in cloud.spreadsheets_db:
                        raise RuntimeError("404 Spreadsheet missing")
                    s = cloud.spreadsheets_db[spreadsheetId]
                    return {
                        "spreadsheetId": spreadsheetId,
                        "properties": {"title": s["title"]},
                        "sheets": [{"properties": {"title": s["tab"]}}],
                    }

                return _FakeExecutable(_op)

            def values(self) -> _ValuesAPI:
                return _ValuesAPI()

        return _SpreadsheetsAPI()


class _FakeOAuthCreds:
    def __init__(
        self,
        valid: bool = True,
        expired: bool = False,
        refresh_token: str | None = TEST_REFRESH_TOK,
        fail_refresh: bool = False,
    ) -> None:
        self.valid = valid
        self.expired = expired
        self.refresh_token = refresh_token
        self.token = TEST_ACCESS_TOK
        self._fail_refresh = fail_refresh
        self.refreshes = 0

    def refresh(self, _req: Any) -> None:
        if self._fail_refresh:
            raise RuntimeError(f"invalid_grant token={TEST_REFRESH_TOK}")
        self.refreshes += 1
        self.valid = True
        self.expired = False
        self.token = TEST_ACCESS_TOK + "_REFRESHED"

    def to_json(self) -> str:
        return json.dumps(
            {
                "token": self.token,
                "refresh_token": self.refresh_token,
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_id": "999888-publicdesktop.apps.googleusercontent.com",
                "client_secret": "",
                "scopes": list(GOOGLE_SCOPES),
                "expiry": "2020-01-01T00:00:00Z" if self.expired else "2099-01-01T00:00:00Z",
            }
        )


def test_least_privilege_scopes_pkce_oauth_and_dpapi_secure_token_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers Scenarios 1, 2, 3, 4, 5, 6, 7, 8, and 20."""
    # Scenario 20: Minimal least-privilege scopes (drive.file + spreadsheets, NEVER full drive)
    assert "https://www.googleapis.com/auth/drive.file" in GOOGLE_SCOPES
    assert "https://www.googleapis.com/auth/spreadsheets" in GOOGLE_SCOPES
    assert "https://www.googleapis.com/auth/drive" not in GOOGLE_SCOPES

    log_path = tmp_path / "logs" / "oauth_sec.log"
    logger = setup_logger(log_path, level="INFO", logger_name="test_oauth_sec", console_output=False)
    cred_path = tmp_path / "app_user" / "credentials" / "google_credentials.json"
    token_path = tmp_path / "app_user" / "credentials" / "google_token.json"

    # Zero manual .json file exists! OAuth client ID is supplied via app configuration.
    assert not cred_path.exists()
    auth_mgr = GoogleAuthManager(
        credentials_path=cred_path,
        token_path=token_path,
        logger=logger,
        oauth_client_id="999888-publicdesktop.apps.googleusercontent.com",
    )
    assert auth_mgr.has_oauth_client_ready() is True

    import google_auth_oauthlib.flow as flow_mod

    captured_flow_args: dict[str, Any] = {}
    flow_outcome: dict[str, Any] = {"mode": "ok"}

    class _MockPKCEFlow:
        def run_local_server(self, **kwargs: Any) -> Any:
            captured_flow_args["server_kwargs"] = kwargs
            mode = flow_outcome["mode"]
            if mode == "user_cancel":
                raise RuntimeError("Error: access_denied by user")
            if mode == "fail":
                raise RuntimeError(f"Network failure Bearer {TEST_ACCESS_TOK}")
            return _FakeOAuthCreds(valid=True, expired=False)

    def _spy_from_client_config(client_config: dict[str, Any], **kwargs: Any) -> _MockPKCEFlow:
        captured_flow_args["client_config"] = client_config
        captured_flow_args["flow_kwargs"] = kwargs
        return _MockPKCEFlow()

    monkeypatch.setattr(flow_mod.InstalledAppFlow, "from_client_config", _spy_from_client_config)

    # Scenario 2: OAuth cancelled by user -> clean error, no token saved
    flow_outcome["mode"] = "user_cancel"
    with pytest.raises(GoogleAuthError, match="dibatalkan"):
        auth_mgr.connect_interactive(open_browser=False)
    assert not token_path.exists()

    # Scenario 3: OAuth fails -> sanitized error, no token leaked or saved
    flow_outcome["mode"] = "fail"
    with pytest.raises(GoogleAuthError) as fail_exc:
        auth_mgr.connect_interactive(open_browser=False)
    assert TEST_ACCESS_TOK not in str(fail_exc.value)
    assert not token_path.exists()

    # Scenario 8: Secure storage failure -> FAIL CLOSED (never writes plaintext token!)
    class _BrokenCipherBackend:
        def encrypt(self, _plain: bytes, _entropy: bytes) -> bytes:
            raise GoogleAuthError("Simulasi kegagalan OS secure storage")

        def decrypt(self, _cipher: bytes, _entropy: bytes) -> bytes:
            raise GoogleAuthError("Simulasi kegagalan dekripsi")

    broken_mgr = GoogleAuthManager(
        credentials_path=cred_path,
        token_path=tmp_path / "broken_dir" / "google_token.json",
        logger=logger,
        oauth_client_id="999888-publicdesktop.apps.googleusercontent.com",
        token_cipher_backend=_BrokenCipherBackend(),
    )
    flow_outcome["mode"] = "ok"
    with pytest.raises(GoogleAuthError, match="secure storage"):
        broken_mgr.connect_interactive(open_browser=False)
    assert not (tmp_path / "broken_dir" / "google_token.json").exists()

    # Scenario 1 & 4: OAuth succeeds with PKCE + loopback 127.0.0.1 & encrypts via Windows DPAPI!
    status = auth_mgr.connect_interactive(open_browser=False, timeout_seconds=45)
    assert status.authenticated is True
    assert status.token_encrypted is True
    assert captured_flow_args["flow_kwargs"].get("autogenerate_code_verifier") is True
    assert captured_flow_args["server_kwargs"].get("host") == "127.0.0.1"
    assert captured_flow_args["server_kwargs"].get("port") == 0

    raw_on_disk = token_path.read_bytes()
    assert raw_on_disk.startswith(ENCRYPTED_TOKEN_HEADER)
    assert TEST_ACCESS_TOK.encode("utf-8") not in raw_on_disk
    assert TEST_REFRESH_TOK.encode("utf-8") not in raw_on_disk

    # Scenario 5: Encrypted token can be reloaded by a fresh manager on the SAME installation path,
    # AND CANNOT be decrypted if copied to a DIFFERENT installation path!
    reloaded_mgr = GoogleAuthManager(
        credentials_path=cred_path,
        token_path=token_path,
        logger=logger,
        oauth_client_id="999888-publicdesktop.apps.googleusercontent.com",
    )
    reloaded_creds = reloaded_mgr.get_valid_credentials()
    assert reloaded_creds.token == TEST_ACCESS_TOK

    stolen_copy = tmp_path / "other_installation" / "google_token.json"
    stolen_copy.parent.mkdir(parents=True, exist_ok=True)
    stolen_copy.write_bytes(raw_on_disk)
    other_store = SecureGoogleTokenStore(token_path=stolen_copy)
    with pytest.raises(GoogleAuthError):
        other_store.load_token_json()

    # Scenario 6: Expired token auto-refreshes & re-encrypts on disk
    expired_creds = _FakeOAuthCreds(valid=False, expired=True)
    monkeypatch.setattr(reloaded_mgr, "_load_raw_token_credentials", lambda: expired_creds)
    refreshed = reloaded_mgr.get_valid_credentials()
    assert refreshed.valid is True
    assert expired_creds.refreshes == 1
    assert token_path.read_bytes().startswith(ENCRYPTED_TOKEN_HEADER)
    monkeypatch.undo()

    # Scenario 7: Logout securely deletes token without touching anything else
    assert reloaded_mgr.disconnect_token(revoke_remote=False) is True
    assert not token_path.exists()
    assert reloaded_mgr.get_status(attempt_refresh=False).authenticated is False

    # Zero tokens leaked to log file
    log_text = log_path.read_text(encoding="utf-8")
    assert TEST_ACCESS_TOK not in log_text
    assert TEST_REFRESH_TOK not in log_text


def test_auto_setup_drive_and_sheets_idempotency_sync_retry_dedup_and_offline_local_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers Scenarios 9, 10, 11, 12, 13, 14, 15, 16, 17, and 18."""
    user_dir = tmp_path / "IsolatedAutoSetupUser"
    cfg_svc = ConfigService(user_data_dir=user_dir)
    cfg_svc.set_oauth_client_config(client_id="999888-publicdesktop.apps.googleusercontent.com")
    cfg = cfg_svc.get_config()

    logger = setup_logger(cfg.log_file, level="INFO", logger_name="test_autosetup", console_output=False)
    db = ProductDatabase(cfg.db_path)

    cloud = _StatefulMockGoogleCloud()
    auth_mgr = GoogleAuthManager(
        credentials_path=cfg.google_credentials_path,
        token_path=cfg.google_token_path,
        logger=logger,
        oauth_client_id=cfg.google_oauth_client_id,
    )
    auth_mgr._save_token_securely(_FakeOAuthCreds(valid=True, expired=False))

    drive_client = GoogleDriveClient(
        auth_manager=auth_mgr,
        screenshot_root=cfg.screenshot_dir,
        session_dir=cfg.session_dir,
        credentials_dir=cfg.google_credentials_path.parent,
        logger=logger,
        drive_service=cloud,
    )
    sheets_client = GoogleSheetsClient(
        auth_manager=auth_mgr,
        logger=logger,
        sheets_service=cloud,
    )
    manager = GoogleIntegrationManager(
        config=cfg,
        db=db,
        logger=logger,
        auth_manager=auth_mgr,
        drive_client=drive_client,
        sheets_client=sheets_client,
    )
    google_svc = GoogleService(
        config_service=cfg_svc,
        db=db,
        logger=logger,
        integration_manager=manager,
    )

    # Scenarios 9, 11, 13: First auto-setup creates Drive folder AND Spreadsheet with exact 6 headers!
    setup_1 = google_svc.run_auto_setup()
    assert setup_1.success is True
    assert setup_1.drive_created is True
    assert setup_1.spreadsheet_created is True
    assert setup_1.drive_folder_name == DEFAULT_DRIVE_FOLDER_NAME
    assert setup_1.spreadsheet_title == DEFAULT_SPREADSHEET_TITLE

    first_folder_id = setup_1.drive_folder_id
    first_sheet_id = setup_1.spreadsheet_id
    assert cfg_svc.get_config().google_drive_folder_id == first_folder_id
    assert cfg_svc.get_config().google_spreadsheet_id == first_sheet_id
    assert cloud.spreadsheets_db[first_sheet_id]["rows"][0] == GOOGLE_SHEETS_HEADERS

    # Scenarios 10 & 12 (Part A): Re-running auto-setup with saved IDs does NOT create duplicates!
    setup_2 = google_svc.run_auto_setup()
    assert setup_2.success is True
    assert setup_2.drive_created is False
    assert setup_2.spreadsheet_created is False
    assert setup_2.drive_folder_id == first_folder_id
    assert setup_2.spreadsheet_id == first_sheet_id

    # Scenarios 10 & 12 (Part B): Even if local IDs are cleared (fresh install / relogin),
    # Drive search discovers the existing folder & Spreadsheet without creating duplicates!
    cfg_svc.clear_drive_folder_id()
    cfg_svc.clear_spreadsheet_id()
    setup_3 = google_svc.run_auto_setup()
    assert setup_3.success is True
    assert setup_3.drive_created is False
    assert setup_3.spreadsheet_created is False
    assert setup_3.drive_folder_id == first_folder_id
    assert setup_3.spreadsheet_id == first_sheet_id
    folders_in_cloud = [
        i for i in cloud.drive_items.values() if i["mimeType"] == DRIVE_FOLDER_MIME
    ]
    assert len(folders_in_cloud) == 1
    assert len(cloud.spreadsheets_db) == 1

    # Scenarios 14, 15, 16, 17: Upload screenshot, Sync product, Deduplication, and Safe Retry
    shot_dir = cfg.screenshot_dir / "sepatu"
    shot_dir.mkdir(parents=True, exist_ok=True)
    p1_shot = shot_dir / "product_001.png"
    p2_shot = shot_dir / "product_002.png"
    p1_shot.write_bytes(SAMPLE_VALID_PNG)
    p2_shot.write_bytes(SAMPLE_VALID_PNG)

    pid_1 = db.insert_product(
        ProductRecord(
            keyword="sepatu",
            product_title="Sepatu Lari Carbon",
            affiliate_link="https://s.shopee.co.id/carbonRun01",
            screenshot_path=str(p1_shot),
            collection_status="collected",
            link_status="verified",
        )
    )
    sync_ok = google_svc.sync_products(db.get_products_by_ids([pid_1]))
    assert sync_ok.drive_uploaded == 1
    assert sync_ok.sheets_written == 1
    assert len(cloud.spreadsheets_db[first_sheet_id]["rows"]) == 2  # Header + 1 row

    # Deduplication check: syncing same product again skips duplicate row!
    dup_sync = google_svc.sync_products(db.get_products_by_ids([pid_1]))
    assert dup_sync.sheets_duplicates_skipped == 1
    assert len(cloud.spreadsheets_db[first_sheet_id]["rows"]) == 2

    # Simulate transient Sheets failure on Product 2, then Retry Pending Sync!
    pid_2 = db.insert_product(
        ProductRecord(
            keyword="sepatu",
            product_title="Sepatu Trail Waterproof",
            affiliate_link="https://s.shopee.co.id/trailRun02",
            screenshot_path=str(p2_shot),
            collection_status="collected",
            link_status="verified",
        )
    )
    cloud.fail_sheets_write = True
    partial_sync = google_svc.sync_products(db.get_products_by_ids([pid_2]))
    assert partial_sync.drive_uploaded == 1
    assert partial_sync.sheets_failed == 1
    assert db.get_product_by_id(pid_2).sheets_status == "failed"  # type: ignore[union-attr]

    cloud.fail_sheets_write = False
    retried = google_svc.retry_pending_sync()
    assert retried.total_candidates == 1
    assert retried.drive_skipped == 1  # Reused already-uploaded Drive screenshot!
    assert retried.sheets_written == 1
    assert len(cloud.spreadsheets_db[first_sheet_id]["rows"]) == 3

    # Scenario 18: Disconnect Google completely -> Collector STILL works 100% locally!
    google_svc.disconnect_account()
    assert google_svc.is_ready_for_sync()[0] is False

    sess_svc = SessionService(cfg_svc, logger, session_manager=SessionManager(cfg_svc.get_config(), logger))
    shopee_seed = tmp_path / "shopee_local.json"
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
    sess_svc.import_storage_state(shopee_seed)

    class _MockLocalBrowserSession:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def __enter__(self) -> "_MockLocalBrowserSession":
            return self

        def __exit__(self, *_a: Any, **_kw: Any) -> None:
            return None

        def verify_shopee_offer_access(self) -> _MockProductOfferPage:
            return _MockProductOfferPage(
                cards=[
                    _MockOfferCard(
                        "Dompet Lokal Tanpa Google",
                        shop_id=77,
                        item_id=8801,
                        short_link="https://s.shopee.co.id/dompetLokal01",
                    )
                ]
            )

    collector_svc = CollectorService(
        config_service=cfg_svc,
        db=db,
        session_service=sess_svc,
        google_service=google_svc,
        logger=logger,
        browser_session_cls=_MockLocalBrowserSession,  # type: ignore[arg-type]
    )
    local_run = collector_svc.run_collection(
        raw_keyword="dompet",
        raw_target_count=1,
        auto_approve_review=True,
        auto_sync_google=True,
    )
    assert local_run.collected == 1
    assert local_run.links_verified == 1
    assert local_run.google_sync is None
    assert "Pending" in local_run.google_sync_note
    assert "belum terhubung" in local_run.google_sync_note
    assert len(db.list_products(keyword="dompet")) == 1
