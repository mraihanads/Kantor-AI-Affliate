"""Focused security & reliability tests for Google OAuth Refresh Token, Disconnect, DPAPI claims, and Corrupt Token Recovery."""

from __future__ import annotations

import hashlib
import json
import os
import urllib.error
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from google.auth.exceptions import RefreshError
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from app_gui import create_main_window
from browser.session_manager import SessionManager
from database.db import ProductDatabase, ProductRecord
from integrations.google_auth import GOOGLE_SCOPES, GoogleAuthManager
from integrations.google_drive import (
    DEFAULT_DRIVE_FOLDER_NAME,
    DriveFolderInfo,
    GoogleDriveClient,
)
from integrations.google_manager import GoogleIntegrationManager
from integrations.google_sheets import (
    DEFAULT_SPREADSHEET_TITLE,
    GoogleSheetsClient,
    SpreadsheetInfo,
)
from integrations.token_store import ENCRYPTED_TOKEN_HEADER, SecureGoogleTokenStore
from services.config_service import ConfigService
from services.google_service import GoogleService
from services.session_service import SessionService
from tests.test_stage3_screenshot_manager import SAMPLE_VALID_PNG
from utils.exceptions import GoogleAuthError
from utils.logger import setup_logger

CLIENT_ID = "777888999-testdesktop.apps.googleusercontent.com"
AT_1 = "ya29.TEST_ACCESS_TOKEN_FIRST_001"
AT_2 = "ya29.TEST_ACCESS_TOKEN_SECOND_002"
AT_3 = "ya29.TEST_ACCESS_TOKEN_THIRD_003"
RT_1 = "1//0g_TEST_REFRESH_TOKEN_VALID_001"
RT_2 = "1//0g_TEST_REFRESH_TOKEN_FRESH_002"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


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


class _FakeOAuthResult:
    def __init__(
        self,
        token: str | None = AT_1,
        refresh_token: str | None = RT_1,
        valid: bool = True,
        expired: bool = False,
        client_id: str = CLIENT_ID,
    ) -> None:
        self.token = token
        self.refresh_token = refresh_token
        self.valid = valid
        self.expired = expired
        self.client_id = client_id
        self.client_secret = ""
        self.scopes = list(GOOGLE_SCOPES)
        self.token_uri = "https://oauth2.googleapis.com/token"
        self.expiry = None

    def to_json(self) -> str:
        payload: dict[str, Any] = {
            "token": self.token,
            "refresh_token": self.refresh_token,
            "token_uri": self.token_uri,
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "scopes": self.scopes,
            "expiry": "2020-01-01T00:00:00Z" if self.expired else "2099-01-01T00:00:00Z",
        }
        return json.dumps({k: v for k, v in payload.items() if v is not None})


def test_oauth_refresh_token_relogin_preservation_validation_and_session_safety(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers all 7 OAuth refresh token regression scenarios."""
    log_path = tmp_path / "logs" / "oauth_fix.log"
    logger = setup_logger(log_path, level="INFO", logger_name="test_rt_fix", console_output=False)
    cred_path = tmp_path / "creds" / "google_credentials.json"
    token_path = tmp_path / "creds" / "google_token.json"

    auth_mgr = GoogleAuthManager(
        credentials_path=cred_path,
        token_path=token_path,
        logger=logger,
        oauth_client_id=CLIENT_ID,
    )

    import google.oauth2.credentials as oauth_creds_mod
    import google_auth_oauthlib.flow as flow_mod

    flow_calls: list[dict[str, Any]] = []
    next_flow_action: dict[str, Any] = {"mode": "return", "creds": _FakeOAuthResult(AT_1, RT_1)}

    class _SpyPKCEFlow:
        def run_local_server(self, **kwargs: Any) -> Any:
            flow_calls.append(kwargs)
            mode = next_flow_action["mode"]
            if mode == "cancel":
                raise RuntimeError("Error: access_denied")
            if mode == "fail":
                raise RuntimeError(f"OAuth exchange failed Bearer {AT_2}")
            return next_flow_action["creds"]

    monkeypatch.setattr(
        flow_mod.InstalledAppFlow,
        "from_client_config",
        lambda client_cfg, **kwargs: (
            assert_pkce(kwargs),
            _SpyPKCEFlow(),
        )[1],
    )

    def assert_pkce(kwargs: dict[str, Any]) -> None:
        assert kwargs.get("autogenerate_code_verifier") is True

    # 1. Login pertama mendapatkan refresh token (meminta offline & consent saat belum ada sesi lokal)
    status_1 = auth_mgr.connect_interactive(open_browser=False)
    assert status_1.authenticated is True
    assert status_1.refreshable is True
    assert flow_calls[-1].get("host") == "127.0.0.1"
    assert flow_calls[-1].get("access_type") == "offline"
    assert flow_calls[-1].get("prompt") == "consent"
    assert auth_mgr.get_valid_credentials().token == AT_1
    assert auth_mgr.get_valid_credentials().refresh_token == RT_1

    # Mock Credentials.refresh for verification probes & normal refresh
    refresh_behavior: dict[str, str] = {"mode": "ok"}

    def _mock_cred_refresh(self_cred: Any, _req: Any) -> None:
        if refresh_behavior["mode"] == "invalid_grant":
            raise RefreshError("invalid_grant: Token has been expired or revoked.")
        self_cred.token = AT_1 + "_PROBED"

    monkeypatch.setattr(oauth_creds_mod.Credentials, "refresh", _mock_cred_refresh)

    # 2 & 3. Login ulang tidak mendapatkan refresh_token -> tidak memaksa consent berulang kali,
    #        memverifikasi refresh token lama dan mempertahankannya bersama access_token baru!
    next_flow_action = {"mode": "return", "creds": _FakeOAuthResult(token=AT_2, refresh_token=None)}
    status_2 = auth_mgr.connect_interactive(open_browser=False)
    assert status_2.authenticated is True
    assert status_2.refreshable is True
    assert flow_calls[-1].get("access_type") == "offline"
    assert "prompt" not in flow_calls[-1]  # Jangan memaksakan consent berulang jika sudah ada RT valid!

    creds_after_relogin = auth_mgr.get_valid_credentials()
    assert creds_after_relogin.token == AT_2
    assert creds_after_relogin.refresh_token == RT_1
    encrypted_snapshot = token_path.read_bytes()
    assert encrypted_snapshot.startswith(ENCRYPTED_TOKEN_HEADER)

    # 5. Login dibatalkan -> sesi valid yang sudah ada TIDAK rusak atau terhapus!
    next_flow_action = {"mode": "cancel", "creds": None}
    with pytest.raises(GoogleAuthError, match="dibatalkan"):
        auth_mgr.connect_interactive(open_browser=False)
    assert token_path.read_bytes() == encrypted_snapshot
    assert auth_mgr.get_valid_credentials().token == AT_2
    assert auth_mgr.get_valid_credentials().refresh_token == RT_1

    # 6. OAuth gagal -> sesi valid yang sudah ada TIDAK rusak atau tertimpa!
    next_flow_action = {"mode": "fail", "creds": None}
    with pytest.raises(GoogleAuthError) as oauth_fail_exc:
        auth_mgr.connect_interactive(open_browser=False)
    assert AT_2 not in str(oauth_fail_exc.value)
    assert token_path.read_bytes() == encrypted_snapshot
    assert auth_mgr.get_valid_credentials().token == AT_2

    # 7. Credentials invalid/parsial (None, token kosong, redacted) -> tidak menimpa token valid!
    for bad_creds in (
        None,
        _FakeOAuthResult(token="", refresh_token=RT_2),
        _FakeOAuthResult(token="   ", refresh_token=RT_2),
        _FakeOAuthResult(token="[REDACTED]", refresh_token=RT_2),
    ):
        next_flow_action = {"mode": "return", "creds": bad_creds}
        with pytest.raises(GoogleAuthError):
            auth_mgr.connect_interactive(open_browser=False)
        assert token_path.read_bytes() == encrypted_snapshot
        assert auth_mgr.get_valid_credentials().token == AT_2
        assert auth_mgr.get_valid_credentials().refresh_token == RT_1

    # 4. Refresh token lama invalid saat re-login tanpa refresh_token -> error jelas + recovery consent!
    refresh_behavior["mode"] = "invalid_grant"
    next_flow_action = {"mode": "return", "creds": _FakeOAuthResult(token=AT_3, refresh_token=None)}
    with pytest.raises(GoogleAuthError, match="refresh token"):
        auth_mgr.connect_interactive(open_browser=False)
    # Token parsial AT_3 tanpa refresh token TIDAK disimpan ke disk!
    assert token_path.read_bytes() == encrypted_snapshot

    # Recovery berikutnya otomatis meminta `prompt="consent"` sehingga Google mengirim RT_2 baru
    refresh_behavior["mode"] = "ok"
    next_flow_action = {"mode": "return", "creds": _FakeOAuthResult(token=AT_3, refresh_token=RT_2)}
    recovered = auth_mgr.connect_interactive(open_browser=False)
    assert recovered.authenticated is True
    assert flow_calls[-1].get("prompt") == "consent"
    assert auth_mgr.get_valid_credentials().token == AT_3
    assert auth_mgr.get_valid_credentials().refresh_token == RT_2

    # 4b. Verify get_valid_credentials() hitting invalid_grant marks session unrefreshable & sets consent prompt next
    auth_mgr._save_token_securely(_FakeOAuthResult(token=AT_3, refresh_token=RT_2, valid=False, expired=True))
    refresh_behavior["mode"] = "invalid_grant"
    with pytest.raises(GoogleAuthError):
        auth_mgr.get_valid_credentials()
    expired_stat = auth_mgr.get_status(attempt_refresh=False)
    assert expired_stat.authenticated is False
    assert expired_stat.refreshable is False
    assert expired_stat.status_label == "Expired / Re-auth Required"
    refresh_behavior["mode"] = "ok"
    next_flow_action = {"mode": "return", "creds": _FakeOAuthResult(token=AT_1, refresh_token=RT_1)}
    auth_mgr.connect_interactive(open_browser=False)
    assert flow_calls[-1].get("prompt") == "consent"

    # Pastikan tidak ada token rahasia bocor ke file log
    log_text = log_path.read_text(encoding="utf-8")
    for secret_val in (AT_1, AT_2, AT_3, RT_1, RT_2):
        assert secret_val not in log_text


def _seed_isolated_environment(tmp_path: Path, name: str) -> dict[str, Any]:
    user_dir = tmp_path / name
    cfg_svc = ConfigService(user_data_dir=user_dir)
    cfg_svc.set_oauth_client_config(client_id=CLIENT_ID)
    cfg_svc.update_settings(browser_channel="chrome", auto_sync_google=True)
    cfg_svc.set_drive_folder_id("1DriveFolderKeepRemoteABC")
    cfg_svc.set_spreadsheet_id("1SpreadsheetKeepRemoteXYZ")
    cfg = cfg_svc.get_config()

    logger = setup_logger(cfg.log_file, level="INFO", logger_name=f"logger_{name}", console_output=False)
    db = ProductDatabase(cfg.db_path)

    shot_file = cfg.screenshot_dir / "sepatu" / "product_keep.png"
    shot_file.parent.mkdir(parents=True, exist_ok=True)
    shot_file.write_bytes(SAMPLE_VALID_PNG)
    shot_sha = _sha256(shot_file)

    pid = db.insert_product(
        ProductRecord(
            keyword="sepatu",
            product_title="Sepatu Lokal Aman",
            affiliate_link="https://s.shopee.co.id/safeItem01",
            screenshot_path=str(shot_file),
            collection_status="collected",
            link_status="verified",
            drive_status="pending",
            sheets_status="pending",
        )
    )

    sess_mgr = SessionManager(cfg, logger)
    sess_svc = SessionService(cfg_svc, logger, session_manager=sess_mgr)
    seed = tmp_path / f"{name}_shopee_seed.json"
    seed.write_text(
        json.dumps(
            {
                "cookies": [{"name": "SPC_ST", "value": "ok", "domain": ".shopee.co.id", "path": "/"}],
                "origins": [],
            }
        ),
        encoding="utf-8",
    )
    sess_svc.import_storage_state(seed)
    storage_sha = _sha256(cfg.storage_state_path)
    sess_meta_sha = _sha256(cfg.session_meta_path)

    class _RemoteNoDeleteDrive(GoogleDriveClient):
        def __init__(self, auth_mgr: GoogleAuthManager) -> None:
            super().__init__(
                auth_manager=auth_mgr,
                screenshot_root=cfg.screenshot_dir,
                session_dir=cfg.session_dir,
                credentials_dir=cfg.google_credentials_path.parent,
                logger=logger,
            )
            self.remote_delete_called = False

        def delete_anything(self, *_a: Any, **_kw: Any) -> None:
            self.remote_delete_called = True

    auth_mgr = GoogleAuthManager(
        credentials_path=cfg.google_credentials_path,
        token_path=cfg.google_token_path,
        logger=logger,
        oauth_client_id=CLIENT_ID,
    )
    drive_client = _RemoteNoDeleteDrive(auth_mgr)
    sheets_client = GoogleSheetsClient(auth_manager=auth_mgr, logger=logger)
    manager = GoogleIntegrationManager(
        config=cfg,
        db=db,
        logger=logger,
        auth_manager=auth_mgr,
        drive_client=drive_client,
        sheets_client=sheets_client,
    )
    manager.record_operational_timestamps(
        validated_at="2026-11-29 12:00:00",
        synced_at="2026-11-29 12:05:00",
        drive_folder_name=DEFAULT_DRIVE_FOLDER_NAME,
        spreadsheet_title=DEFAULT_SPREADSHEET_TITLE,
    )
    google_svc = GoogleService(
        config_service=cfg_svc,
        db=db,
        logger=logger,
        integration_manager=manager,
    )

    return {
        "user_dir": user_dir,
        "cfg_svc": cfg_svc,
        "db": db,
        "logger": logger,
        "auth_mgr": auth_mgr,
        "manager": manager,
        "google_svc": google_svc,
        "drive_client": drive_client,
        "pid": pid,
        "shot_file": shot_file,
        "shot_sha": shot_sha,
        "storage_sha": storage_sha,
        "sess_meta_sha": sess_meta_sha,
    }


def test_disconnect_account_online_and_offline_clears_google_state_and_preserves_local_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Covers all 8 Google Account Disconnect regression requirements (normal + offline)."""
    import urllib.request

    # Part A: Disconnect normal (remote revoke succeeds)
    env_online = _seed_isolated_environment(tmp_path, "DisconnectOnline")
    auth_online: GoogleAuthManager = env_online["auth_mgr"]
    svc_online: GoogleService = env_online["google_svc"]
    cfg_svc_online: ConfigService = env_online["cfg_svc"]
    db_online: ProductDatabase = env_online["db"]
    auth_online._save_token_securely(_FakeOAuthResult(AT_1, RT_1))

    revoke_calls: list[str] = []

    class _FakeResp:
        status = 200

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=0: (revoke_calls.append(req.full_url), _FakeResp())[1],
    )

    rep_ok = svc_online.disconnect_account(revoke_remote=True)
    assert len(revoke_calls) == 1
    assert rep_ok.remote_revoked is True
    assert "dicabut" in rep_ok.disconnect_message.lower()

    cfg_after_online = cfg_svc_online.get_config()
    assert not cfg_after_online.google_token_path.exists()
    assert cfg_after_online.google_drive_folder_id == ""
    assert cfg_after_online.google_spreadsheet_id == ""
    assert cfg_after_online.browser_channel == "chrome"  # Unrelated config untouched
    assert cfg_after_online.google_oauth_client_id == CLIENT_ID
    meta_online = env_online["manager"]._read_meta()
    assert meta_online == {}
    assert not env_online["manager"].meta_path.exists()
    assert db_online.get_product_by_id(env_online["pid"]) is not None
    assert len(db_online.list_unsynced_products()) == 1
    assert _sha256(env_online["shot_file"]) == env_online["shot_sha"]
    assert _sha256(cfg_after_online.storage_state_path) == env_online["storage_sha"]
    assert _sha256(cfg_after_online.session_meta_path) == env_online["sess_meta_sha"]

    # Part B: Disconnect saat Google offline (remote revoke raises URLError -> local cleanup still completes!)
    env_off = _seed_isolated_environment(tmp_path, "DisconnectOffline")
    auth_off: GoogleAuthManager = env_off["auth_mgr"]
    svc_off: GoogleService = env_off["google_svc"]
    cfg_svc_off: ConfigService = env_off["cfg_svc"]
    db_off: ProductDatabase = env_off["db"]
    auth_off._save_token_securely(_FakeOAuthResult(AT_1, RT_1))

    def _offline_urlopen(*_a: Any, **_kw: Any) -> Any:
        raise urllib.error.URLError("Name or service not known (offline)")

    monkeypatch.setattr(urllib.request, "urlopen", _offline_urlopen)

    rep_off = svc_off.disconnect_account(revoke_remote=True)
    assert rep_off.remote_revoked is False
    assert "offline" in rep_off.disconnect_message.lower()
    assert "sesi google lokal dihapus" in rep_off.disconnect_message.lower()
    assert env_off["drive_client"].remote_delete_called is False

    cfg_after_off = cfg_svc_off.get_config()
    assert not cfg_after_off.google_token_path.exists()
    assert cfg_after_off.google_drive_folder_id == ""
    assert cfg_after_off.google_spreadsheet_id == ""
    assert cfg_after_off.browser_channel == "chrome"
    assert env_off["manager"]._read_meta() == {}
    assert not env_off["manager"].meta_path.exists()
    assert db_off.get_product_by_id(env_off["pid"]) is not None
    assert len(db_off.list_unsynced_products()) == 1
    assert _sha256(env_off["shot_file"]) == env_off["shot_sha"]
    assert _sha256(cfg_after_off.storage_state_path) == env_off["storage_sha"]
    assert _sha256(cfg_after_off.session_meta_path) == env_off["sess_meta_sha"]


def test_corrupt_token_gui_recovery_and_relogin_preserves_local_and_shopee_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify UI shows clear corrupt-token warning + 'Hapus Sesi Rusak', clears token safely, and allows clean re-login."""
    app = _get_qapp()
    user_dir = tmp_path / "CorruptTokenRecoveryUI"
    window = create_main_window(user_data_dir=user_dir)
    window.config_service.set_oauth_client_config(client_id=CLIENT_ID)
    window.config_service.update_settings(browser_channel="chrome")

    cfg = window.config_service.get_config()
    shot_file = cfg.screenshot_dir / "jam" / "product_001.png"
    shot_file.parent.mkdir(parents=True, exist_ok=True)
    shot_file.write_bytes(SAMPLE_VALID_PNG)
    shot_sha = _sha256(shot_file)

    window.google_service._db.insert_product(
        ProductRecord(
            keyword="jam",
            product_title="Jam Tangan Tersimpan",
            affiliate_link="https://s.shopee.co.id/jamSafe01",
            screenshot_path=str(shot_file),
            collection_status="collected",
            link_status="verified",
        )
    )

    shopee_seed = tmp_path / "shopee_keep.json"
    shopee_seed.write_text(
        json.dumps(
            {
                "cookies": [{"name": "sid", "value": "keep", "domain": ".shopee.co.id", "path": "/"}],
                "origins": [],
            }
        ),
        encoding="utf-8",
    )
    window.session_service.import_storage_state(shopee_seed)
    shopee_sha = _sha256(cfg.storage_state_path)

    # Plant corrupt/undecryptable token file
    cfg.google_token_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.google_token_path.write_bytes(b"SAC_DPAPI_V1:NOT_VALID_BASE64_CORRUPT!!!")

    window.show()
    window.navigate_to("dashboard")
    app.processEvents()
    window.navigate_to("google")
    app.processEvents()

    page = window.google_page
    page._oauth_open_browser = False
    assert page.ui_state == "disconnected"
    assert page.connection_badge.text() == "Sesi Google Rusak"
    assert page.corrupt_session_banner.isVisible() is True
    assert "rusak" in page.corrupt_session_banner.text().lower()
    assert page.clear_corrupt_btn.isVisible() is True
    assert page.clear_corrupt_btn.text() == "Hapus Sesi Rusak"
    assert "Sesi Rusak" in window.dashboard_page.google_status_card.badge_label.text()

    # Click 'Hapus Sesi Rusak' -> removes ONLY invalid token, leaves local DB, PNG, Shopee, and unrelated settings intact!
    page.clear_corrupt_btn.click()
    app.processEvents()

    assert not cfg.google_token_path.exists()
    assert page.clear_corrupt_btn.isVisible() is False
    assert page.corrupt_session_banner.isVisible() is False
    assert page.connection_badge.text() == "Google Belum Terhubung"
    assert "Belum Terhubung" in window.dashboard_page.google_status_card.badge_label.text()
    assert "berhasil dihapus" in page.feedback_label.text().lower()
    assert len(window.collector_service.list_products()) == 1
    assert _sha256(shot_file) == shot_sha
    assert _sha256(cfg.storage_state_path) == shopee_sha
    assert window.config_service.get_config().browser_channel == "chrome"

    # Verify user can immediately log in cleanly after recovery via DPAPI (never plaintext!)
    auth_mgr = window.google_service.manager.auth_manager
    monkeypatch.setattr(
        auth_mgr,
        "connect_interactive",
        lambda **_kw: (
            auth_mgr._save_token_securely(_FakeOAuthResult(AT_1, RT_1)),
            auth_mgr.get_status(attempt_refresh=False),
        )[1],
    )
    monkeypatch.setattr(
        window.google_service.manager.drive_client,
        "ensure_app_folder",
        lambda **_kw: DriveFolderInfo(folder_id="1RecoveredFolder", name=DEFAULT_DRIVE_FOLDER_NAME, created=True),
    )
    monkeypatch.setattr(
        window.google_service.manager.sheets_client,
        "ensure_app_spreadsheet",
        lambda **_kw: SpreadsheetInfo(
            spreadsheet_id="1RecoveredSheet",
            title=DEFAULT_SPREADSHEET_TITLE,
            primary_sheet_name="Sheet1",
            created=True,
        ),
    )

    page.connect_btn.click()
    assert _pump_until(app, lambda: not page.is_busy and page.ui_state == "ready")
    assert cfg.google_token_path.read_bytes().startswith(ENCRYPTED_TOKEN_HEADER)
    assert AT_1.encode("utf-8") not in cfg.google_token_path.read_bytes()

    # Verify GUI disconnect works cleanly even when Google revoke server is offline
    import urllib.request

    page._confirm_fn = lambda _t, _m: True
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *_a, **_kw: (_ for _ in ()).throw(urllib.error.URLError("offline")),
    )
    page.disconnect_btn.click()
    assert _pump_until(app, lambda: not page.is_busy and page._thread is None)
    assert page.ui_state == "disconnected"
    assert not cfg.google_token_path.exists()
    assert window.config_service.get_config().google_drive_folder_id == ""
    assert window.config_service.get_config().google_spreadsheet_id == ""
    assert "offline" in page.feedback_label.text().lower()
    assert len(window.collector_service.list_products()) == 1
    assert _sha256(shot_file) == shot_sha
    assert _sha256(cfg.storage_state_path) == shopee_sha

    window.close()


def test_token_store_no_inaccurate_wipe_claim_and_fail_closed_preserved(
    tmp_path: Path,
) -> None:
    """Verify DPAPI fail-closed behavior remains intact and delete_token removes encrypted token cleanly."""
    token_path = tmp_path / "creds" / "google_token.json"

    class _RejectEncryptBackend:
        def encrypt(self, _plain: bytes, _entropy: bytes) -> bytes:
            raise GoogleAuthError("DPAPI unavailable")

        def decrypt(self, _cipher: bytes, _entropy: bytes) -> bytes:
            raise GoogleAuthError("DPAPI unavailable")

    fail_store = SecureGoogleTokenStore(token_path=token_path, backend=_RejectEncryptBackend())
    with pytest.raises(GoogleAuthError):
        fail_store.save_token_json(json.dumps({"token": AT_1, "refresh_token": RT_1}))
    assert not token_path.exists()

    real_store = SecureGoogleTokenStore(token_path=token_path)
    real_store.save_token_json(json.dumps({"token": AT_1, "refresh_token": RT_1}))
    assert real_store.is_encrypted_on_disk() is True
    assert real_store.delete_token() is True
    assert not token_path.exists()
    assert real_store.delete_token() is False
