"""Automated verification tests proving explicit Isolated Test Mode never touches production paths."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

import app_gui
from browser.session_manager import SessionManager
from collector.screenshot_manager import ScreenshotManager
from config import BASE_DIR, AppConfig, upsert_env_variable
from database.db import ProductDatabase, ProductRecord
from integrations.google_auth import GoogleAuthManager
from integrations.google_manager import GoogleIntegrationManager
from integrations.token_store import (
    ENCRYPTED_TOKEN_HEADER,
    SecureGoogleTokenStore,
    derive_installation_entropy,
)
from main import main as cli_main
from services.config_service import ConfigService
from services.google_service import GoogleService
from services.session_service import SessionService
from tests.test_stage3_screenshot_manager import SAMPLE_VALID_PNG
from utils.cli import handle_google_configuration_menu
from utils.exceptions import GoogleAuthError, SessionSecurityError
from utils.logger import setup_logger
from utils.paths import (
    APP_DATA_FOLDER_NAME,
    APP_DATA_TEST_FOLDER_NAME,
    TEST_DATA_DIR_ENV_VAR,
    TEST_MODE_ENV_VAR,
    IsolatedTestPathError,
    get_production_user_data_dir,
    get_test_user_data_dir,
    get_user_data_dir,
    get_workspace_production_paths,
    is_test_mode,
)


class _DeterministicTestCipherBackend:
    """In-memory entropy-bound XOR cipher backend for testing token storage isolation offline."""

    def encrypt(self, plaintext: bytes, entropy: bytes) -> bytes:
        digest = hashlib.sha256(b"test-key|" + entropy).digest()
        cipher = bytes(b ^ digest[i % len(digest)] for i, b in enumerate(plaintext))
        return entropy[:8] + cipher

    def decrypt(self, ciphertext: bytes, entropy: bytes) -> bytes:
        if len(ciphertext) < 8 or ciphertext[:8] != entropy[:8]:
            raise GoogleAuthError("Entropy mismatch across installations.")
        digest = hashlib.sha256(b"test-key|" + entropy).digest()
        payload = ciphertext[8:]
        return bytes(b ^ digest[i % len(digest)] for i, b in enumerate(payload))


def _get_qapp() -> QApplication:
    inst = QApplication.instance()
    if isinstance(inst, QApplication):
        return inst
    return QApplication([])


def _is_same_or_inside(candidate: Path, root: Path) -> bool:
    rc = candidate.resolve()
    rr = root.resolve()
    return rc == rr or rr in rc.parents


def _assert_no_overlap_with_production(
    test_cfg: AppConfig,
    prod_appdata_cfg: AppConfig,
    prod_ws_cfg: AppConfig,
) -> None:
    test_paths = {
        k: Path(v).resolve()
        for k, v in test_cfg.runtime_paths_summary().items()
        if k != "test_mode"
    }
    prod_appdata_paths = {
        Path(v).resolve()
        for k, v in prod_appdata_cfg.runtime_paths_summary().items()
        if k != "test_mode"
    }
    prod_ws_paths = {
        Path(v).resolve()
        for k, v in prod_ws_cfg.runtime_paths_summary().items()
        if k != "test_mode"
    }

    for label, tp in test_paths.items():
        assert not _is_same_or_inside(tp, prod_appdata_cfg.base_dir), (
            f"{label} ({tp}) overlapped production AppData dir ({prod_appdata_cfg.base_dir})"
        )
        assert tp not in prod_appdata_paths, f"{label} ({tp}) matched production AppData path"
        assert tp not in prod_ws_paths, f"{label} ({tp}) matched production workspace path"
        for ws_forbidden in get_workspace_production_paths(BASE_DIR):
            assert not _is_same_or_inside(tp, ws_forbidden), (
                f"{label} ({tp}) overlapped workspace production path ({ws_forbidden})"
            )


def test_path_resolution_explicit_test_mode_vs_production(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_appdata))
    monkeypatch.delenv(TEST_MODE_ENV_VAR, raising=False)
    monkeypatch.delenv(TEST_DATA_DIR_ENV_VAR, raising=False)

    prod_dir = get_production_user_data_dir(ensure_exists=False)
    assert prod_dir == (fake_local_appdata / APP_DATA_FOLDER_NAME).resolve()
    assert is_test_mode() is False
    assert get_user_data_dir(ensure_exists=False) == prod_dir

    # Enabling test mode via env var routes get_user_data_dir to ShopeeAffiliateCollector_Test
    monkeypatch.setenv(TEST_MODE_ENV_VAR, "1")
    assert is_test_mode() is True
    default_test_dir = get_user_data_dir(ensure_exists=False)
    assert default_test_dir == (fake_local_appdata / APP_DATA_TEST_FOLDER_NAME).resolve()
    assert default_test_dir != prod_dir
    assert not prod_dir.exists()

    # Custom test data dir override works cleanly
    custom_test_root = tmp_path / "CustomIsolatedTestRoot"
    monkeypatch.setenv(TEST_DATA_DIR_ENV_VAR, str(custom_test_root))
    assert get_test_user_data_dir(ensure_exists=False) == custom_test_root.resolve()
    assert get_user_data_dir(ensure_exists=False) == custom_test_root.resolve()

    # Invalid boolean in SHOPEE_COLLECTOR_TEST_MODE must fail closed
    monkeypatch.setenv(TEST_MODE_ENV_VAR, "invalid_mode")
    with pytest.raises(ValueError):
        is_test_mode()


def test_all_runtime_paths_desktop_and_cli_isolated_from_production(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_appdata))
    monkeypatch.delenv(TEST_MODE_ENV_VAR, raising=False)
    monkeypatch.delenv(TEST_DATA_DIR_ENV_VAR, raising=False)

    # Pollute os.environ with production-like paths & Google IDs
    prod_appdata_dir = (fake_local_appdata / APP_DATA_FOLDER_NAME).resolve()
    monkeypatch.setenv("DB_PATH", str(prod_appdata_dir / "data" / "collector.db"))
    monkeypatch.setenv("GOOGLE_TOKEN_PATH", str(prod_appdata_dir / "credentials" / "google_token.json"))
    monkeypatch.setenv("GOOGLE_CREDENTIALS_PATH", str(prod_appdata_dir / "credentials" / "google_credentials.json"))
    monkeypatch.setenv("SESSION_DIR", str(prod_appdata_dir / "session"))
    monkeypatch.setenv("BROWSER_PROFILE_DIR", str(prod_appdata_dir / "session" / "browser_profile"))
    monkeypatch.setenv("STORAGE_STATE_PATH", str(prod_appdata_dir / "session" / "storage_state.json"))
    monkeypatch.setenv("LOG_DIR", str(prod_appdata_dir / "logs"))
    monkeypatch.setenv("LOG_FILE", str(prod_appdata_dir / "logs" / "collector.log"))
    monkeypatch.setenv("SCREENSHOT_DIR", str(prod_appdata_dir / "output" / "screenshots"))
    monkeypatch.setenv("GOOGLE_SPREADSHEET_ID", "1ProdSheetId1234567890")
    monkeypatch.setenv("GOOGLE_DRIVE_FOLDER_ID", "1ProdDriveFolder12345")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "prod-client.apps.googleusercontent.com")

    prod_appdata_cfg = AppConfig.for_desktop(user_data_dir=prod_appdata_dir, test_mode=False)
    prod_ws_cfg = AppConfig._from_mapping({}, base_dir=BASE_DIR, default_db_rel="collector.db", test_mode=False)

    # 1. Desktop isolated test mode
    test_desktop_cfg = AppConfig.for_desktop(test_mode=True)
    test_desktop_cfg.validate()
    assert test_desktop_cfg.test_mode is True
    assert test_desktop_cfg.base_dir == (fake_local_appdata / APP_DATA_TEST_FOLDER_NAME).resolve()
    assert test_desktop_cfg.google_spreadsheet_id == ""
    assert test_desktop_cfg.google_drive_folder_id == ""
    assert test_desktop_cfg.google_oauth_client_id == ""
    _assert_no_overlap_with_production(test_desktop_cfg, prod_appdata_cfg, prod_ws_cfg)

    # 2. CLI AppConfig.from_env in explicit test mode (with polluted os.environ!)
    custom_cli_test_dir = tmp_path / "CliIsolatedTest"
    test_cli_cfg = AppConfig.from_env(test_mode=True, test_data_dir=custom_cli_test_dir)
    test_cli_cfg.validate()
    assert test_cli_cfg.test_mode is True
    assert test_cli_cfg.base_dir == custom_cli_test_dir.resolve()
    assert test_cli_cfg.google_spreadsheet_id == ""
    assert test_cli_cfg.google_drive_folder_id == ""
    assert test_cli_cfg.google_oauth_client_id == ""
    _assert_no_overlap_with_production(test_cli_cfg, prod_appdata_cfg, prod_ws_cfg)

    # 3. ConfigService in test mode
    cfg_svc = ConfigService(test_mode=True)
    assert cfg_svc.is_test_mode is True
    assert cfg_svc.user_data_dir == (fake_local_appdata / APP_DATA_TEST_FOLDER_NAME).resolve()
    _assert_no_overlap_with_production(cfg_svc.get_config(), prod_appdata_cfg, prod_ws_cfg)


def test_fail_closed_guards_reject_production_and_escaped_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_appdata))
    prod_appdata_dir = (fake_local_appdata / APP_DATA_FOLDER_NAME).resolve()

    # Direct attempts to point test_data_dir to production AppData or workspace root/folders must fail
    forbidden_roots = [
        prod_appdata_dir,
        prod_appdata_dir / "nested",
        BASE_DIR,
        BASE_DIR / "credentials",
        BASE_DIR / "session",
        BASE_DIR / "logs",
        BASE_DIR / "output",
    ]
    for bad_root in forbidden_roots:
        with pytest.raises(IsolatedTestPathError):
            get_test_user_data_dir(test_data_dir=bad_root, ensure_exists=False)
        with pytest.raises(IsolatedTestPathError):
            AppConfig.for_desktop(user_data_dir=bad_root, test_mode=True)

    # Attempts inside test .env to point any runtime artifact out of test_root or to production must fail
    isolated_root = tmp_path / "IsolatedSandbox"
    isolated_root.mkdir(parents=True, exist_ok=True)
    outside_escape = tmp_path / "OutsideDir" / "escaped_file"

    for env_key, bad_val in [
        ("DB_PATH", str(prod_appdata_dir / "data" / "collector.db")),
        ("GOOGLE_TOKEN_PATH", str(BASE_DIR / "credentials" / "google_token.json")),
        ("GOOGLE_CREDENTIALS_PATH", str(outside_escape)),
        ("GOOGLE_OAUTH_CONFIG_PATH", str(BASE_DIR / "config" / "google_oauth_client.json")),
        ("BROWSER_PROFILE_DIR", str(BASE_DIR / "session" / "browser_profile")),
        ("STORAGE_STATE_PATH", "../escape_state.json"),
        ("LOG_FILE", str(prod_appdata_dir / "logs" / "collector.log")),
        ("SCREENSHOT_DIR", str(BASE_DIR / "output" / "screenshots")),
    ]:
        (isolated_root / ".env").write_text(f"{env_key}={bad_val}\n", encoding="utf-8")
        cfg = AppConfig.for_desktop(user_data_dir=isolated_root, test_mode=True)
        with pytest.raises(IsolatedTestPathError):
            cfg.validate()


def test_encrypted_token_oauth_config_db_session_logs_screenshots_and_meta_isolated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_appdata))

    prod_root = (fake_local_appdata / APP_DATA_FOLDER_NAME).resolve()
    test_root = (fake_local_appdata / APP_DATA_TEST_FOLDER_NAME).resolve()

    # Seed production directory with sentinel artifacts to ensure they are NEVER modified or read
    prod_cfg = AppConfig.for_desktop(user_data_dir=prod_root, test_mode=False)
    prod_cfg.validate()
    upsert_env_variable(prod_cfg.env_file_path, "GOOGLE_SPREADSHEET_ID", "1ProdSheetSentinel12345", update_os_environ=False)
    upsert_env_variable(prod_cfg.env_file_path, "GOOGLE_DRIVE_FOLDER_ID", "1ProdDriveSentinel12345", update_os_environ=False)

    backend = _DeterministicTestCipherBackend()
    prod_store = SecureGoogleTokenStore(prod_cfg.google_token_path, backend=backend)
    prod_token_payload = json.dumps({
        "token": "ya29.PROD_SENTINEL_TOKEN",
        "refresh_token": "1//PROD_SENTINEL_REFRESH",
        "client_id": "prod-client.apps.googleusercontent.com",
    })
    prod_store.save_token_json(prod_token_payload)
    prod_token_sha = hashlib.sha256(prod_cfg.google_token_path.read_bytes()).hexdigest()

    prod_cfg.google_credentials_path.write_text(
        json.dumps({
            "installed": {
                "client_id": "prod-client.apps.googleusercontent.com",
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_secret": "GOCSPX-prod-secret",
            }
        }),
        encoding="utf-8",
    )
    prod_db = ProductDatabase(prod_cfg.db_path)
    prod_db.insert_product(ProductRecord(keyword="prod_kw", product_title="Prod Item", affiliate_link="https://s.shopee.co.id/prod1"))

    # Initialize isolated test mode runtime components
    test_cfg_svc = ConfigService(test_mode=True)
    test_cfg = test_cfg_svc.get_config()
    assert test_cfg.base_dir == test_root
    assert test_cfg.google_spreadsheet_id == ""
    assert test_cfg.google_drive_folder_id == ""

    # 1. Encrypted token storage isolation & installation-bound entropy
    assert derive_installation_entropy(test_cfg.google_token_path) != derive_installation_entropy(
        prod_cfg.google_token_path
    )
    test_store = SecureGoogleTokenStore(test_cfg.google_token_path, backend=backend)
    test_token_payload = json.dumps({
        "token": "ya29.TEST_ISOLATED_TOKEN",
        "refresh_token": "1//TEST_ISOLATED_REFRESH",
        "client_id": "test-client.apps.googleusercontent.com",
    })
    test_store.save_token_json(test_token_payload)
    assert test_cfg.google_token_path.read_bytes().startswith(ENCRYPTED_TOKEN_HEADER)
    assert json.loads(test_store.load_token_json() or "{}")["client_id"] == "test-client.apps.googleusercontent.com"

    # Cross-directory token copy must fail decryption due to different path-bound entropy
    copied_store = SecureGoogleTokenStore(tmp_path / "copied" / "google_token.json", backend=backend)
    copied_store.token_path.parent.mkdir(parents=True, exist_ok=True)
    copied_store.token_path.write_bytes(prod_cfg.google_token_path.read_bytes())
    with pytest.raises(GoogleAuthError):
        copied_store.load_token_json()

    # 2. Separate OAuth credentials/config in test mode
    test_cfg.google_credentials_path.write_text(
        json.dumps({
            "installed": {
                "client_id": "test-client.apps.googleusercontent.com",
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_secret": "GOCSPX-test-secret",
            }
        }),
        encoding="utf-8",
    )
    logger = setup_logger(test_cfg.log_file, level=test_cfg.log_level, logger_name="test_isolation_logger", console_output=False)
    test_db = ProductDatabase(test_cfg.db_path)
    gmgr = GoogleIntegrationManager(config=test_cfg, db=test_db, logger=logger)
    resolved_oauth = gmgr.auth_manager.resolve_client_config()
    assert resolved_oauth.client_config["installed"]["client_id"] == "test-client.apps.googleusercontent.com"
    assert gmgr.meta_path == test_cfg.google_meta_path
    gmgr.record_operational_timestamps(validated_at="2026-11-29 14:00:00", drive_folder_name="Test Folder")
    assert test_cfg.google_meta_path.exists()
    assert not prod_cfg.google_meta_path.exists()

    # 3. Database isolation
    test_db.insert_product(ProductRecord(keyword="test_kw", product_title="Test Item", affiliate_link="https://s.shopee.co.id/test1"))
    assert test_db.count_products() == 1
    assert prod_db.count_products() == 1
    assert prod_db.list_products()[0].product_title == "Prod Item"

    # 4. Browser profile, storage_state, and session_meta isolation
    sm = SessionManager(config=test_cfg, logger=logger)
    sm.set_active_mode("profile")
    (test_cfg.browser_profile_dir).mkdir(parents=True, exist_ok=True)
    (test_cfg.browser_profile_dir / "Preferences").write_text("{}", encoding="utf-8")
    assert test_cfg.session_meta_path.exists()
    assert not prod_cfg.session_meta_path.exists()
    assert not prod_cfg.browser_profile_dir.exists()

    # 5. Logs and screenshots isolation
    shot_mgr = ScreenshotManager(
        screenshot_root=test_cfg.screenshot_dir,
        logger=logger,
        base_dir=test_cfg.base_dir,
        session_dir=test_cfg.session_dir,
    )
    shot_dest = shot_mgr.allocate_unique_path("test_kw")
    shot_dest.write_bytes(SAMPLE_VALID_PNG)
    logger.info("Isolated test artifact check")
    assert test_cfg.log_file.exists()
    assert shot_dest.exists()
    assert _is_same_or_inside(shot_dest, test_cfg.screenshot_dir)
    assert not prod_cfg.log_file.exists()
    assert not list(prod_cfg.screenshot_dir.rglob("*.png"))

    # Verify production token and .env were untouched
    assert hashlib.sha256(prod_cfg.google_token_path.read_bytes()).hexdigest() == prod_token_sha
    prod_reloaded = AppConfig.for_desktop(user_data_dir=prod_root, test_mode=False)
    assert prod_reloaded.google_spreadsheet_id == "1ProdSheetSentinel12345"
    assert prod_reloaded.google_drive_folder_id == "1ProdDriveSentinel12345"


def test_cli_and_gui_entrypoints_enforce_isolated_test_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake_local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_appdata))
    monkeypatch.delenv(TEST_MODE_ENV_VAR, raising=False)
    monkeypatch.delenv(TEST_DATA_DIR_ENV_VAR, raising=False)

    prod_dir = (fake_local_appdata / APP_DATA_FOLDER_NAME).resolve()
    cli_test_dir = tmp_path / "CliRunnerTestDir"

    # CLI --test-mode --test-data-dir --show-paths
    rc = cli_main(["--test-mode", "--test-data-dir", str(cli_test_dir), "--show-paths"])
    assert rc == 0
    out = capsys.readouterr().out
    assert str(cli_test_dir.resolve()) in out
    assert str(prod_dir) not in out

    # CLI --test-mode --check-config writes log only inside test dir
    rc_chk = cli_main(["--test-mode", "--test-data-dir", str(cli_test_dir), "--check-config"])
    assert rc_chk == 0
    assert (cli_test_dir / "logs" / "collector.log").exists()
    assert not prod_dir.exists()

    # CLI rejects production dir when --test-mode is active
    rc_bad = cli_main(["--test-mode", "--test-data-dir", str(prod_dir), "--check-config"])
    assert rc_bad == 1

    # CLI Google configuration menu reload preserves test_mode and avoids polluting os.environ
    monkeypatch.delenv("GOOGLE_SPREADSHEET_ID", raising=False)
    test_cfg = AppConfig.from_env(test_mode=True, test_data_dir=cli_test_dir)
    logger = setup_logger(test_cfg.log_file, level="INFO", logger_name="test_cli_reload", console_output=False)
    db = ProductDatabase(test_cfg.db_path)
    gmgr = GoogleIntegrationManager(config=test_cfg, db=db, logger=logger)
    answers = iter(["2", "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms", "7"])
    updated_cfg = handle_google_configuration_menu(
        config=test_cfg,
        google_manager=gmgr,
        input_fn=lambda _p="": next(answers),
        output_fn=lambda _m="": None,
    )
    assert updated_cfg.test_mode is True
    assert updated_cfg.base_dir == cli_test_dir.resolve()
    assert updated_cfg.google_spreadsheet_id == "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms"
    assert "GOOGLE_SPREADSHEET_ID" not in os.environ

    # Desktop GUI create_main_window in isolated test mode
    _get_qapp()
    gui_test_dir = tmp_path / "GuiRunnerTestDir"
    win = app_gui.create_main_window(test_mode=True, test_data_dir=gui_test_dir)
    try:
        assert win.config_service.is_test_mode is True
        assert win.config_service.user_data_dir == gui_test_dir.resolve()
        assert "[ISOLATED TEST MODE]" in win.windowTitle()
        assert win.settings_page.user_data_path_value.text() == str(gui_test_dir.resolve())
        assert not prod_dir.exists()
    finally:
        win.close()


def test_oauth_config_test_mode_isolation_no_prod_fallback_and_clear_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify OAuth config resolution, provisioning, no prod fallback, path escape guards, and UI messaging."""
    import integrations.google_oauth_config as oauth_cfg_mod

    fake_local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_appdata))
    monkeypatch.delenv(TEST_MODE_ENV_VAR, raising=False)
    monkeypatch.delenv(TEST_DATA_DIR_ENV_VAR, raising=False)

    # Simulate populated production OAuth sources (built-in constant, bundled prod file, prod AppData credentials)
    monkeypatch.setattr(
        oauth_cfg_mod,
        "DEFAULT_APP_OAUTH_CLIENT_ID",
        "999000-prod-builtin.apps.googleusercontent.com",
    )
    monkeypatch.setattr(
        oauth_cfg_mod,
        "DEFAULT_APP_OAUTH_CLIENT_SECRET",
        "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AK",
    )
    prod_bundle_cfg = tmp_path / "ProdBundle" / "config" / "google_oauth_client.json"
    prod_bundle_cfg.parent.mkdir(parents=True, exist_ok=True)
    prod_bundle_cfg.write_text(
        json.dumps(
            oauth_cfg_mod.build_installed_client_config(
                client_id="999111-prod-bundle.apps.googleusercontent.com",
                client_secret="GOCSPX-PROD_BUNDLE_SECRET",
            )
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        oauth_cfg_mod,
        "get_resource_path",
        lambda _rel="": prod_bundle_cfg,
    )

    prod_root = (fake_local_appdata / APP_DATA_FOLDER_NAME).resolve()
    prod_cfg = AppConfig.for_desktop(user_data_dir=prod_root, test_mode=False)
    prod_cfg.validate()
    prod_cfg.google_credentials_path.write_text(
        json.dumps(
            oauth_cfg_mod.build_installed_client_config(
                client_id="999222-prod-cred.apps.googleusercontent.com",
                client_secret="GOCSPX-PROD_CRED_SECRET",
            )
        ),
        encoding="utf-8",
    )

    # 1. Production mode uses production OAuth config sources
    prod_logger = setup_logger(prod_cfg.log_file, level="INFO", logger_name="test_prod_oauth", console_output=False)
    prod_db = ProductDatabase(prod_cfg.db_path)
    prod_gmgr = GoogleIntegrationManager(config=prod_cfg, db=prod_db, logger=prod_logger)
    prod_resolved = prod_gmgr.auth_manager.resolve_client_config()
    assert prod_resolved.source == "app_builtin"
    assert prod_resolved.client_config["installed"]["client_id"] == "999000-prod-builtin.apps.googleusercontent.com"

    # 2. Test mode creates <test_root>/config and NEVER falls back to production OAuth sources
    test_cfg = AppConfig.for_desktop(test_mode=True)
    test_cfg.validate()
    assert test_cfg.google_oauth_config_path is not None
    assert test_cfg.google_oauth_config_path.parent.exists()
    assert test_cfg.google_oauth_config_path.parent.name == "config"

    test_logger = setup_logger(test_cfg.log_file, level="INFO", logger_name="test_iso_oauth", console_output=False)
    test_db = ProductDatabase(test_cfg.db_path)
    test_gmgr = GoogleIntegrationManager(config=test_cfg, db=test_db, logger=test_logger)

    assert test_gmgr.auth_manager.has_oauth_client_ready() is False
    with pytest.raises(GoogleAuthError) as missing_exc:
        test_gmgr.auth_manager.resolve_client_config()
    err_text = str(missing_exc.value)
    assert "Isolated Test Mode" in err_text
    assert str(test_cfg.google_oauth_config_path) in err_text
    assert str(test_cfg.google_credentials_path) in err_text
    assert "GOCSPX-" not in err_text

    # Direct resolver in test_mode must also return None instead of falling back to production bundle/builtin
    assert (
        oauth_cfg_mod.resolve_oauth_client_config(
            test_mode=True,
            allowed_root_dir=test_cfg.base_dir,
        )
        is None
    )

    # 3. GUI displays clear, secret-free missing-OAuth guidance in test mode
    app = _get_qapp()
    win = app_gui.create_main_window(test_mode=True)
    try:
        win.show()
        win.navigate_to("google")
        app.processEvents()
        assert win.google_page.corrupt_session_banner.isVisible() is True
        banner_txt = win.google_page.corrupt_session_banner.text()
        assert str(test_cfg.google_oauth_config_path) in banner_txt
        assert "GOCSPX-" not in banner_txt

        assert win.google_page.connect_google() is False
        assert win.google_page.feedback_label.isVisible() is True
        assert str(test_cfg.google_oauth_config_path) in win.google_page.feedback_label.text()
    finally:
        win.close()

    # 4. Path escape & production path guards on resolver and provisioning
    outside_json = tmp_path / "OutsideOAuth" / "google_oauth_client.json"
    outside_json.parent.mkdir(parents=True, exist_ok=True)
    outside_json.write_text(
        json.dumps(
            oauth_cfg_mod.build_installed_client_config(
                client_id="111222-test-desktop.apps.googleusercontent.com",
                client_secret="GOCSPX-TEST_ONLY_SECRET_123",
            )
        ),
        encoding="utf-8",
    )

    with pytest.raises(IsolatedTestPathError):
        oauth_cfg_mod.resolve_oauth_client_config(
            bundled_resource_path=outside_json,
            test_mode=True,
            allowed_root_dir=test_cfg.base_dir,
        )
    with pytest.raises(IsolatedTestPathError):
        oauth_cfg_mod.resolve_oauth_client_config(
            credentials_path=prod_cfg.google_credentials_path,
            test_mode=True,
            allowed_root_dir=test_cfg.base_dir,
        )
    # Reject copying from production AppData or workspace credentials
    with pytest.raises(IsolatedTestPathError):
        oauth_cfg_mod.provision_test_oauth_config(
            test_root=test_cfg.base_dir,
            source_json_path=prod_cfg.google_credentials_path,
        )
    if (BASE_DIR / "credentials" / "google_credentials.json").exists():
        with pytest.raises(IsolatedTestPathError):
            oauth_cfg_mod.provision_test_oauth_config(
                test_root=test_cfg.base_dir,
                source_json_path=BASE_DIR / "credentials" / "google_credentials.json",
            )

    # 5. Provisioning testing OAuth config via CLI --set-test-oauth-config places file strictly in <test_root>/config/
    rc_prov = cli_main([
        "--test-mode",
        "--set-test-oauth-config",
        str(outside_json),
    ])
    assert rc_prov == 0
    prov_out = capsys.readouterr().out
    assert str(test_cfg.google_oauth_config_path) in prov_out
    assert "GOCSPX-" not in prov_out
    assert test_cfg.google_oauth_config_path.exists()

    # Refusing --set-test-oauth-config outside --test-mode
    rc_non_test = cli_main(["--set-test-oauth-config", str(outside_json)])
    assert rc_non_test == 1
    capsys.readouterr()

    # Now resolver in test mode resolves from <test_root>/config/google_oauth_client.json (NOT production!)
    resolved_test = test_gmgr.auth_manager.resolve_client_config()
    assert resolved_test.source == "test_oauth_config"
    assert resolved_test.client_config["installed"]["client_id"] == "111222-test-desktop.apps.googleusercontent.com"

    # CLI --show-paths shows Configured (source=test_oauth_config) without leaking secret
    rc_paths = cli_main(["--test-mode", "--show-paths"])
    assert rc_paths == 0
    paths_out = capsys.readouterr().out
    assert "Configured (source=test_oauth_config)" in paths_out
    assert "GOCSPX-" not in paths_out

    # Test GUI GooglePage now reports OAuth client ready (still Disconnected, zero live OAuth)
    win2 = app_gui.create_main_window(test_mode=True)
    try:
        win2.show()
        win2.navigate_to("google")
        app.processEvents()
        assert win2.google_service.has_oauth_client_ready() is True
        assert win2.google_page.corrupt_session_banner.isVisible() is False
    finally:
        win2.close()

    # Verify production credentials file was never modified
    prod_cred_data = json.loads(prod_cfg.google_credentials_path.read_text(encoding="utf-8"))
    assert prod_cred_data["installed"]["client_id"] == "999222-prod-cred.apps.googleusercontent.com"


def test_isolated_test_mode_disconnect_removes_google_meta_and_preserves_local_and_prod_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify disconnect in isolated test mode deletes google_token.json and google_meta.json (no empty {} file)
    while preserving test products, screenshots, Shopee session, test OAuth config, and all production artifacts.
    """
    import integrations.google_oauth_config as oauth_cfg_mod

    fake_local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_appdata))
    monkeypatch.delenv(TEST_MODE_ENV_VAR, raising=False)
    monkeypatch.delenv(TEST_DATA_DIR_ENV_VAR, raising=False)

    backend = _DeterministicTestCipherBackend()

    # 1. Seed production sentinel data (must remain 100% untouched)
    prod_root = (fake_local_appdata / APP_DATA_FOLDER_NAME).resolve()
    prod_cfg = AppConfig.for_desktop(user_data_dir=prod_root, test_mode=False)
    prod_cfg.validate()
    upsert_env_variable(prod_cfg.env_file_path, "GOOGLE_DRIVE_FOLDER_ID", "1ProdDriveKeep12345", update_os_environ=False)
    upsert_env_variable(prod_cfg.env_file_path, "GOOGLE_SPREADSHEET_ID", "1ProdSheetKeep12345", update_os_environ=False)
    SecureGoogleTokenStore(prod_cfg.google_token_path, backend=backend).save_token_json(
        json.dumps({
            "token": "ya29.PROD_KEEP",
            "refresh_token": "1//PROD_KEEP",
            "client_id": "prod.apps.googleusercontent.com",
        })
    )
    prod_cfg.google_meta_path.write_text(
        json.dumps({"last_validated_at": "2026-11-29 10:00:00", "drive_folder_name": "Prod Folder"}),
        encoding="utf-8",
    )
    prod_token_sha = hashlib.sha256(prod_cfg.google_token_path.read_bytes()).hexdigest()
    prod_meta_sha = hashlib.sha256(prod_cfg.google_meta_path.read_bytes()).hexdigest()
    prod_env_sha = hashlib.sha256(prod_cfg.env_file_path.read_bytes()).hexdigest()

    # 2. Seed isolated test mode environment with OAuth config, token, metadata, DB product, screenshot, and Shopee session
    test_cfg_svc = ConfigService(test_mode=True)
    test_cfg_svc.set_drive_folder_id("1TestDriveIdToClear123")
    test_cfg_svc.set_spreadsheet_id("1TestSheetIdToClear123")
    test_cfg = test_cfg_svc.get_config()

    assert test_cfg.google_oauth_config_path is not None
    test_cfg.google_oauth_config_path.parent.mkdir(parents=True, exist_ok=True)
    test_cfg.google_oauth_config_path.write_text(
        json.dumps(
            oauth_cfg_mod.build_installed_client_config(
                client_id="111222-test-disconnect.apps.googleusercontent.com",
                client_secret="GOCSPX-TEST_DISCONNECT_SECRET",
            )
        ),
        encoding="utf-8",
    )
    test_oauth_sha = hashlib.sha256(test_cfg.google_oauth_config_path.read_bytes()).hexdigest()

    test_logger = setup_logger(test_cfg.log_file, level="INFO", logger_name="test_disconnect_iso", console_output=False)
    test_db = ProductDatabase(test_cfg.db_path)

    test_shot = test_cfg.screenshot_dir / "sepatu" / "product_001.png"
    test_shot.parent.mkdir(parents=True, exist_ok=True)
    test_shot.write_bytes(SAMPLE_VALID_PNG)
    test_shot_sha = hashlib.sha256(test_shot.read_bytes()).hexdigest()

    pid = test_db.insert_product(
        ProductRecord(
            keyword="sepatu",
            product_title="Sepatu Testing Tetap Aman",
            affiliate_link="https://s.shopee.co.id/testKeep01",
            screenshot_path=str(test_shot),
            collection_status="collected",
            link_status="verified",
            drive_status="pending",
            sheets_status="pending",
        )
    )

    sess_svc = SessionService(config_service=test_cfg_svc, logger=test_logger)
    shopee_seed = tmp_path / "shopee_test_seed.json"
    shopee_seed.write_text(
        json.dumps({"cookies": [{"name": "SPC_EC", "value": "test_cookie", "domain": ".shopee.co.id", "path": "/"}], "origins": []}),
        encoding="utf-8",
    )
    sess_svc.import_storage_state(shopee_seed)
    test_storage_sha = hashlib.sha256(test_cfg.storage_state_path.read_bytes()).hexdigest()
    test_sess_meta_sha = hashlib.sha256(test_cfg.session_meta_path.read_bytes()).hexdigest()

    auth_mgr = GoogleAuthManager(
        credentials_path=test_cfg.google_credentials_path,
        token_path=test_cfg.google_token_path,
        logger=test_logger,
        bundled_oauth_path=test_cfg.google_oauth_config_path,
        token_cipher_backend=backend,
        test_mode=True,
        allowed_root_dir=test_cfg.base_dir,
    )
    auth_mgr._save_token_securely(
        type(
            "_FakeToken",
            (),
            {
                "token": "ya29.TEST_DISCONNECT_TOK",
                "refresh_token": "1//TEST_DISCONNECT_RT",
                "to_json": staticmethod(
                    lambda: json.dumps({
                        "token": "ya29.TEST_DISCONNECT_TOK",
                        "refresh_token": "1//TEST_DISCONNECT_RT",
                        "token_uri": "https://oauth2.googleapis.com/token",
                        "client_id": "111222-test-disconnect.apps.googleusercontent.com",
                        "client_secret": "GOCSPX-TEST_DISCONNECT_SECRET",
                    })
                ),
            },
        )()
    )
    gmgr = GoogleIntegrationManager(config=test_cfg, db=test_db, logger=test_logger, auth_manager=auth_mgr)
    gmgr.record_operational_timestamps(
        validated_at="2026-11-29 14:30:00",
        synced_at="2026-11-29 14:35:00",
        drive_folder_name="Shopee Product Collector",
        spreadsheet_title="Shopee Affiliate Product Collection",
    )
    assert test_cfg.google_token_path.exists()
    assert test_cfg.google_meta_path.exists()

    google_svc = GoogleService(config_service=test_cfg_svc, db=test_db, logger=test_logger, integration_manager=gmgr)

    # 3. Execute offline disconnect (no live OAuth / no remote revoke call)
    report = google_svc.disconnect_account(revoke_remote=False)
    assert report.auth_status.token_present is False
    assert report.auth_status.authenticated is False
    assert report.remote_revoked is None

    # Both token and google_meta.json must be completely removed (no empty `{}` file left on disk!)
    assert not test_cfg.google_token_path.exists()
    assert not test_cfg.google_meta_path.exists()
    assert not gmgr.meta_path.exists()
    assert gmgr._read_meta() == {}

    # Drive/Spreadsheet IDs in test .env cleared, while test OAuth client config stays available
    cfg_after = test_cfg_svc.get_config()
    assert cfg_after.google_drive_folder_id == ""
    assert cfg_after.google_spreadsheet_id == ""
    assert hashlib.sha256(test_cfg.google_oauth_config_path.read_bytes()).hexdigest() == test_oauth_sha

    # Local products, screenshot, and Shopee session remain intact
    assert test_db.get_product_by_id(pid) is not None
    assert len(test_db.list_unsynced_products()) == 1
    assert hashlib.sha256(test_shot.read_bytes()).hexdigest() == test_shot_sha
    assert hashlib.sha256(test_cfg.storage_state_path.read_bytes()).hexdigest() == test_storage_sha
    assert hashlib.sha256(test_cfg.session_meta_path.read_bytes()).hexdigest() == test_sess_meta_sha

    # Also verify clear_corrupt_session removes google_meta.json when only last_validated_at existed
    gmgr.record_operational_timestamps(validated_at="2026-11-29 14:40:00")
    assert test_cfg.google_meta_path.exists()
    google_svc.clear_corrupt_session()
    assert not test_cfg.google_meta_path.exists()

    # 4. Production files remain 100% untouched
    assert hashlib.sha256(prod_cfg.google_token_path.read_bytes()).hexdigest() == prod_token_sha
    assert hashlib.sha256(prod_cfg.google_meta_path.read_bytes()).hexdigest() == prod_meta_sha
    assert hashlib.sha256(prod_cfg.env_file_path.read_bytes()).hexdigest() == prod_env_sha


def _create_dir_link_or_junction(link_path: Path, target_dir: Path) -> bool:
    """Create a real directory junction/symlink if OS policy allows; return False if blocked by sandbox/OS policy."""
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        try:
            import _winapi

            create_junction = getattr(_winapi, "CreateJunction", None)
            if callable(create_junction):
                create_junction(str(target_dir), str(link_path))
                return True
        except OSError:
            pass
    try:
        os.symlink(target_dir, link_path, target_is_directory=True)
        return True
    except OSError:
        return False


def test_symlink_and_junction_escape_rejected_on_validation_and_session_reset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify symlinks/NTFS junctions inside test root or session_dir fail closed without deleting target files."""
    import stat as stat_mod
    import browser.session_manager as sm_mod
    import utils.paths as paths_mod

    fake_local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_appdata))
    monkeypatch.delenv(TEST_MODE_ENV_VAR, raising=False)
    monkeypatch.delenv(TEST_DATA_DIR_ENV_VAR, raising=False)

    dummy_outside = tmp_path / "DummyProtectedOutsideTarget"
    dummy_outside.mkdir(parents=True, exist_ok=True)
    sentinel_file = dummy_outside / "keep_me.txt"
    sentinel_file.write_text("DO_NOT_DELETE_ME", encoding="utf-8")

    # 0. Verify `is_reparse_point_or_symlink` detects both POSIX S_IFLNK and Windows FILE_ATTRIBUTE_REPARSE_POINT
    probe_path = tmp_path / "ReparseProbe"
    probe_path.mkdir(parents=True, exist_ok=True)
    real_lstat = os.lstat

    class _FakeReparseStat:
        st_mode = stat_mod.S_IFDIR | 0o755
        st_file_attributes = getattr(stat_mod, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)

    class _FakeSymlinkStat:
        st_mode = stat_mod.S_IFLNK | 0o777
        st_file_attributes = 0

    monkeypatch.setattr(
        os,
        "lstat",
        lambda p: _FakeReparseStat() if Path(p) == probe_path else real_lstat(p),
    )
    if os.name == "nt":
        assert paths_mod.is_reparse_point_or_symlink(probe_path) is True
    monkeypatch.setattr(
        os,
        "lstat",
        lambda p: _FakeSymlinkStat() if Path(p) == probe_path else real_lstat(p),
    )
    assert paths_mod.is_reparse_point_or_symlink(probe_path) is True
    monkeypatch.setattr(os, "lstat", real_lstat)

    # 1. Junction/symlink at test_data_dir itself must be rejected
    junction_root = tmp_path / "JunctionTestRoot"
    created_root_link = _create_dir_link_or_junction(junction_root, dummy_outside)
    if not created_root_link:
        junction_root.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(
            os,
            "lstat",
            lambda p: _FakeSymlinkStat() if Path(p) == junction_root else real_lstat(p),
        )
    with pytest.raises(IsolatedTestPathError):
        get_test_user_data_dir(test_data_dir=junction_root, ensure_exists=False)
    monkeypatch.setattr(os, "lstat", real_lstat)
    assert sentinel_file.read_text(encoding="utf-8") == "DO_NOT_DELETE_ME"

    # 2. Junction/symlink inside browser_profile_dir during SessionManager.reset_session() must fail closed
    test_root = tmp_path / "SafeTestRoot"
    cfg = AppConfig.for_desktop(test_mode=True, test_data_dir=test_root)
    cfg.validate()
    logger = setup_logger(cfg.log_file, level="INFO", logger_name="test_junction_reset", console_output=False)
    sm = SessionManager(config=cfg, logger=logger)

    cfg.browser_profile_dir.mkdir(parents=True, exist_ok=True)
    (cfg.browser_profile_dir / "Preferences").write_text("{}", encoding="utf-8")
    escape_link = cfg.browser_profile_dir / "escape_junction"
    created_escape = _create_dir_link_or_junction(escape_link, dummy_outside)
    if not created_escape:
        escape_link.mkdir(parents=True, exist_ok=True)
        (escape_link / "nested.txt").write_text("nested", encoding="utf-8")
        monkeypatch.setattr(
            os,
            "lstat",
            lambda p: _FakeSymlinkStat() if Path(p) == escape_link else real_lstat(p),
        )

    with pytest.raises((SessionSecurityError, IsolatedTestPathError)):
        sm.reset_session()

    # Target directory and sentinel file MUST remain 100% intact!
    assert sentinel_file.exists()
    assert sentinel_file.read_text(encoding="utf-8") == "DO_NOT_DELETE_ME"

    # Also AppConfig.validate() rejects existing junction inside session tree
    with pytest.raises(IsolatedTestPathError):
        cfg.validate()

    monkeypatch.setattr(os, "lstat", real_lstat)
    if created_escape:
        if os.name == "nt":
            os.rmdir(escape_link)
        else:
            escape_link.unlink()
    else:
        sm._ensure_session_root()
        (escape_link / "nested.txt").unlink(missing_ok=True)
        escape_link.rmdir()
    assert sentinel_file.exists()

    # 3. Direct junction at browser_profile_dir pointing outside test_root fails validation & reset
    profile_junction = cfg.session_dir / "browser_profile"
    if profile_junction.exists():
        for item in list(profile_junction.iterdir()):
            item.unlink()
        os.rmdir(profile_junction)
    created_prof = _create_dir_link_or_junction(profile_junction, dummy_outside)
    if not created_prof:
        profile_junction.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(
            os,
            "lstat",
            lambda p: _FakeSymlinkStat() if Path(p) == profile_junction else real_lstat(p),
        )
    with pytest.raises((SessionSecurityError, IsolatedTestPathError)):
        sm_mod._safe_rmtree_no_follow(profile_junction, context="browser_profile_dir")
    with pytest.raises((SessionSecurityError, IsolatedTestPathError)):
        sm.reset_session()
    monkeypatch.setattr(os, "lstat", real_lstat)
    assert sentinel_file.exists()
    assert sentinel_file.read_text(encoding="utf-8") == "DO_NOT_DELETE_ME"


def test_ambiguous_test_mode_activation_screenshot_validation_and_import_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ambiguous test mode flags/env fail closed, screenshot_dir validates pre-write, and prod imports are blocked."""
    import integrations.google_oauth_config as oauth_cfg_mod

    fake_local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_appdata))
    monkeypatch.delenv(TEST_MODE_ENV_VAR, raising=False)
    monkeypatch.delenv(TEST_DATA_DIR_ENV_VAR, raising=False)

    prod_root = (fake_local_appdata / APP_DATA_FOLDER_NAME).resolve()
    custom_test_root = tmp_path / "ExplicitTestRoot"

    # 1. SHOPEE_COLLECTOR_TEST_DATA_DIR set WITHOUT SHOPEE_COLLECTOR_TEST_MODE=1 must fail closed (never fallback to prod!)
    monkeypatch.setenv(TEST_DATA_DIR_ENV_VAR, str(custom_test_root))
    with pytest.raises(ValueError, match="ambigu"):
        is_test_mode()
    with pytest.raises(ValueError, match="ambigu"):
        get_user_data_dir(ensure_exists=False)
    with pytest.raises(ValueError, match="ambigu"):
        ConfigService()
    with pytest.raises(ValueError, match="ambigu"):
        AppConfig.for_desktop()
    with pytest.raises(ValueError, match="ambigu"):
        AppConfig.from_env()
    assert cli_main(["--show-paths"]) == 1
    assert app_gui.main(["--smoke-test-ms", "50"]) == 1
    assert not prod_root.exists()

    # 2. --test-mode / test_mode=True paired with SHOPEE_COLLECTOR_TEST_MODE=0 must fail closed
    monkeypatch.setenv(TEST_MODE_ENV_VAR, "0")
    with pytest.raises(ValueError, match="ambigu"):
        is_test_mode(True)
    assert cli_main(["--test-mode", "--show-paths"]) == 1
    assert app_gui.main(["--test-mode", "--smoke-test-ms", "50"]) == 1
    assert not prod_root.exists()

    # 3. Conflicting user_data_dir and test_data_dir fail closed
    monkeypatch.delenv(TEST_MODE_ENV_VAR, raising=False)
    monkeypatch.delenv(TEST_DATA_DIR_ENV_VAR, raising=False)
    with pytest.raises(ValueError, match="ambigu"):
        ConfigService(user_data_dir=tmp_path / "DirA", test_mode=True, test_data_dir=tmp_path / "DirB")
    assert app_gui.main([
        "--test-mode",
        "--user-data-dir",
        str(tmp_path / "DirA"),
        "--test-data-dir",
        str(tmp_path / "DirB"),
        "--smoke-test-ms",
        "50",
    ]) == 1

    # 4. ConfigService.update_settings(screenshot_dir=...) rejects escaping/production path BEFORE writing .env
    cfg_svc = ConfigService(test_mode=True, test_data_dir=custom_test_root)
    assert not cfg_svc.env_file_path.exists()
    with pytest.raises(IsolatedTestPathError):
        cfg_svc.update_settings(screenshot_dir=str(prod_root / "output" / "screenshots"))
    with pytest.raises(IsolatedTestPathError):
        cfg_svc.update_settings(screenshot_dir=str(tmp_path / "OutsideScreenshots"))
    assert not cfg_svc.env_file_path.exists()

    # Relative path inside test_root is allowed and resolved safely inside test_root
    updated_cfg = cfg_svc.update_settings(screenshot_dir="output/custom_shots")
    assert updated_cfg.screenshot_dir == (custom_test_root / "output" / "custom_shots").resolve()

    # 5. Block importing credentials/storage_state from production AppData or workspace in test_mode
    prod_cfg = AppConfig.for_desktop(user_data_dir=prod_root, test_mode=False)
    prod_cfg.validate()
    prod_cfg.google_credentials_path.write_text(
        json.dumps(
            oauth_cfg_mod.build_installed_client_config(
                client_id="999333-prod-import.apps.googleusercontent.com",
                client_secret="GOCSPX-PROD_IMPORT_SECRET",
            )
        ),
        encoding="utf-8",
    )
    prod_cfg.storage_state_path.write_text(
        json.dumps({"cookies": [{"name": "SPC_ST", "value": "prod_secret", "domain": ".shopee.co.id", "path": "/"}], "origins": []}),
        encoding="utf-8",
    )

    test_cfg = cfg_svc.get_config()
    test_logger = setup_logger(test_cfg.log_file, level="INFO", logger_name="test_import_guards", console_output=False)
    auth_mgr = GoogleAuthManager(
        credentials_path=test_cfg.google_credentials_path,
        token_path=test_cfg.google_token_path,
        logger=test_logger,
        test_mode=True,
        allowed_root_dir=test_cfg.base_dir,
    )
    sm = SessionManager(config=test_cfg, logger=test_logger)

    with pytest.raises(IsolatedTestPathError):
        auth_mgr.import_credentials_file(prod_cfg.google_credentials_path)
    if (BASE_DIR / "credentials" / "google_credentials.json").exists():
        with pytest.raises(IsolatedTestPathError):
            auth_mgr.import_credentials_file(BASE_DIR / "credentials" / "google_credentials.json")
    assert not test_cfg.google_credentials_path.exists()

    with pytest.raises(IsolatedTestPathError):
        sm.import_storage_state(prod_cfg.storage_state_path)
    assert not test_cfg.storage_state_path.exists()


def test_shopee_logout_gui_banner_entry_consistency_and_refresh_config_sync(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Verify visible MainWindow test banner, CLI/GUI consistency, Shopee logout isolation, and refresh_config sync."""
    fake_local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_appdata))
    monkeypatch.delenv(TEST_MODE_ENV_VAR, raising=False)
    monkeypatch.delenv(TEST_DATA_DIR_ENV_VAR, raising=False)

    prod_root = (fake_local_appdata / APP_DATA_FOLDER_NAME).resolve()
    prod_cfg = AppConfig.for_desktop(user_data_dir=prod_root, test_mode=False)
    prod_cfg.validate()
    prod_cfg.storage_state_path.write_text(
        json.dumps({"cookies": [{"name": "SPC_EC", "value": "prod_keep", "domain": ".shopee.co.id", "path": "/"}], "origins": []}),
        encoding="utf-8",
    )
    prod_state_sha = hashlib.sha256(prod_cfg.storage_state_path.read_bytes()).hexdigest()

    # 1. CLI & GUI entry points use the exact same isolated test root and paths
    cli_cfg = AppConfig.from_env(test_mode=True)
    gui_cfg = AppConfig.for_desktop(test_mode=True)
    assert cli_cfg.runtime_paths_summary() == gui_cfg.runtime_paths_summary()

    assert cli_main(["--test-mode", "--check-config"]) == 0
    cli_out = capsys.readouterr().out
    assert "[ISOLATED TEST MODE]" in cli_out

    # 2. MainWindow displays visible in-window [ISOLATED TEST MODE] banner only in test mode
    _get_qapp()
    win_test = app_gui.create_main_window(test_mode=True)
    try:
        win_test.show()
        assert win_test.test_mode_banner.isVisible() is True
        assert "[ISOLATED TEST MODE]" in win_test.test_mode_banner_label.text()
        assert str(win_test.config_service.user_data_dir) in win_test.test_mode_banner_label.text()
        win_test.apply_theme_mode("light", persist=False)
        assert win_test.test_mode_banner.isVisible() is True

        # 3. Shopee logout (reset_session) in test mode preserves test DB, screenshots, Google config, and production
        t_cfg = win_test.config_service.get_config()
        test_shot = t_cfg.screenshot_dir / "jaket" / "product_001.png"
        test_shot.parent.mkdir(parents=True, exist_ok=True)
        test_shot.write_bytes(SAMPLE_VALID_PNG)
        shot_sha = hashlib.sha256(test_shot.read_bytes()).hexdigest()

        db = ProductDatabase(t_cfg.db_path)
        pid = db.insert_product(ProductRecord(keyword="jaket", product_title="Jaket Test", screenshot_path=str(test_shot)))

        t_cfg.browser_profile_dir.mkdir(parents=True, exist_ok=True)
        (t_cfg.browser_profile_dir / "Cookies").write_text("test-cookie-db", encoding="utf-8")
        seed_state = tmp_path / "test_shopee_state.json"
        seed_state.write_text(
            json.dumps({"cookies": [{"name": "SPC_EC", "value": "test_cookie", "domain": ".shopee.co.id", "path": "/"}], "origins": []}),
            encoding="utf-8",
        )
        win_test.session_service.import_storage_state(seed_state)
        assert t_cfg.storage_state_path.exists()
        assert t_cfg.session_meta_path.exists()

        win_test.session_service.reset_session()
        assert not t_cfg.browser_profile_dir.exists()
        assert not t_cfg.storage_state_path.exists()
        assert not t_cfg.session_meta_path.exists()
        assert db.get_product_by_id(pid) is not None
        assert hashlib.sha256(test_shot.read_bytes()).hexdigest() == shot_sha

        # 4. GoogleIntegrationManager.refresh_config updates token_path, token_store, meta_path, and drive_client paths
        alt_test_dir = tmp_path / "AltIsolatedTestRoot"
        alt_cfg = AppConfig.for_desktop(test_mode=True, test_data_dir=alt_test_dir)
        alt_cfg.validate()
        gmgr = win_test.google_service.manager
        gmgr.refresh_config(alt_cfg)
        assert gmgr.meta_path == alt_cfg.google_meta_path
        assert gmgr.auth_manager.token_path == alt_cfg.google_token_path
        assert gmgr.auth_manager.token_store.token_path == alt_cfg.google_token_path
        assert gmgr.drive_client.screenshot_root == alt_cfg.screenshot_dir
        assert gmgr.drive_client.session_dir == alt_cfg.session_dir
        assert gmgr.drive_client.credentials_dir == alt_cfg.google_credentials_path.parent
    finally:
        win_test.close()

    # Normal (non-test) window hides test_mode_banner
    win_prod = app_gui.create_main_window(user_data_dir=tmp_path / "NormalUserDir", test_mode=False)
    try:
        win_prod.show()
        assert win_prod.test_mode_banner.isVisible() is False
    finally:
        win_prod.close()

    # Production storage_state remains 100% untouched
    assert hashlib.sha256(prod_cfg.storage_state_path.read_bytes()).hexdigest() == prod_state_sha


def test_workspace_dotenv_and_frozen_meipass_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify workspace .env cannot activate/redirect test mode and PyInstaller frozen _MEIPASS stays isolated."""
    fake_local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_appdata))
    monkeypatch.delenv(TEST_MODE_ENV_VAR, raising=False)
    monkeypatch.delenv(TEST_DATA_DIR_ENV_VAR, raising=False)

    # 1. Subprocess test: simulate workspace .env attempting to inject SHOPEE_COLLECTOR_TEST_MODE=1
    #    and SHOPEE_COLLECTOR_TEST_DATA_DIR while process env did NOT set them.
    probe_script = (
        "import os, dotenv\n"
        "from utils.paths import TEST_MODE_ENV_VAR, TEST_DATA_DIR_ENV_VAR, is_test_mode\n"
        "def fake_load_dotenv(*args, **kwargs):\n"
        "    os.environ[TEST_MODE_ENV_VAR] = '1'\n"
        "    os.environ[TEST_DATA_DIR_ENV_VAR] = r'" + str(tmp_path / "InjectedDir") + "'\n"
        "    return True\n"
        "dotenv.load_dotenv = fake_load_dotenv\n"
        "import config\n"
        "assert TEST_MODE_ENV_VAR not in os.environ\n"
        "assert TEST_DATA_DIR_ENV_VAR not in os.environ\n"
        "assert is_test_mode() is False\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe_script],
        cwd=str(BASE_DIR),
        env={k: v for k, v in os.environ.items() if k not in {TEST_MODE_ENV_VAR, TEST_DATA_DIR_ENV_VAR}},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Workspace .env stripping failed: {proc.stderr}\n{proc.stdout}"

    # If process env DID set SHOPEE_COLLECTOR_TEST_MODE=1 explicitly, workspace .env must NOT clear it
    env_with_explicit = {
        k: v for k, v in os.environ.items() if k != TEST_DATA_DIR_ENV_VAR
    }
    env_with_explicit[TEST_MODE_ENV_VAR] = "1"
    probe_keep_script = (
        "import os, dotenv\n"
        "from utils.paths import TEST_MODE_ENV_VAR, TEST_DATA_DIR_ENV_VAR, is_test_mode\n"
        "def fake_load_dotenv(*args, **kwargs):\n"
        "    os.environ[TEST_DATA_DIR_ENV_VAR] = r'" + str(tmp_path / "InjectedDir") + "'\n"
        "    return True\n"
        "dotenv.load_dotenv = fake_load_dotenv\n"
        "import config\n"
        "assert os.environ.get(TEST_MODE_ENV_VAR) == '1'\n"
        "assert TEST_DATA_DIR_ENV_VAR not in os.environ\n"
        "assert is_test_mode() is True\n"
    )
    proc2 = subprocess.run(
        [sys.executable, "-c", probe_keep_script],
        cwd=str(BASE_DIR),
        env=env_with_explicit,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc2.returncode == 0, f"Explicit test env preservation failed: {proc2.stderr}\n{proc2.stdout}"

    # 2. Frozen sys.frozen / sys._MEIPASS isolation
    fake_meipass = (tmp_path / "PyInstallerMEIPASS").resolve()
    fake_meipass.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(fake_meipass), raising=False)

    with pytest.raises(RuntimeError, match="_MEIPASS"):
        get_test_user_data_dir(test_data_dir=fake_meipass / "runtime", ensure_exists=False)

    monkeypatch.setenv(TEST_MODE_ENV_VAR, "1")
    frozen_test_root = get_test_user_data_dir(ensure_exists=True)
    assert frozen_test_root == (fake_local_appdata / APP_DATA_TEST_FOLDER_NAME).resolve()
    assert fake_meipass not in frozen_test_root.parents
    frozen_cfg = AppConfig.for_desktop(test_mode=True)
    frozen_cfg.validate()
    assert frozen_cfg.base_dir == frozen_test_root


def test_direct_construction_bypass_guards_across_runtime_modules(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Direct instantiation of DB, Screenshots, Logger, TokenStore, and GoogleAuthManager enforces test guards."""
    fake_local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_appdata))
    monkeypatch.delenv(TEST_MODE_ENV_VAR, raising=False)
    monkeypatch.delenv(TEST_DATA_DIR_ENV_VAR, raising=False)

    prod_root = (fake_local_appdata / APP_DATA_FOLDER_NAME).resolve()
    test_root = (fake_local_appdata / APP_DATA_TEST_FOLDER_NAME).resolve()
    rogue_root = (tmp_path / "RogueOutsideDir").resolve()
    rogue_root.mkdir(parents=True, exist_ok=True)

    # Enable ambient isolated test mode via environment variable only (bypassing AppConfig/ConfigService)
    monkeypatch.setenv(TEST_MODE_ENV_VAR, "1")
    test_logger = setup_logger(test_root / "logs" / "direct.log", logger_name="direct_test_ok")

    # 1. Production AppData & Workspace & Rogue outside paths MUST be rejected by direct constructors
    for bad_db in [
        prod_root / "data" / "collector.db",
        BASE_DIR / "collector.db",
        rogue_root / "collector.db",
    ]:
        with pytest.raises(IsolatedTestPathError):
            ProductDatabase(bad_db)

    for bad_shots in [
        prod_root / "output" / "screenshots",
        BASE_DIR / "output" / "screenshots",
        rogue_root / "shots",
    ]:
        with pytest.raises(IsolatedTestPathError):
            ScreenshotManager(bad_shots, test_logger)

    for bad_log in [
        prod_root / "logs" / "collector.log",
        BASE_DIR / "logs" / "collector.log",
        rogue_root / "collector.log",
    ]:
        with pytest.raises(IsolatedTestPathError):
            setup_logger(bad_log, logger_name="direct_test_bad")

    for bad_tok in [
        prod_root / "credentials" / "google_token.json",
        BASE_DIR / "credentials" / "google_token.json",
        rogue_root / "google_token.json",
    ]:
        with pytest.raises(IsolatedTestPathError):
            SecureGoogleTokenStore(bad_tok, backend=_DeterministicTestCipherBackend())

    with pytest.raises(IsolatedTestPathError):
        GoogleAuthManager(
            credentials_path=prod_root / "credentials" / "google_credentials.json",
            token_path=test_root / "credentials" / "google_token.json",
            logger=test_logger,
            token_cipher_backend=_DeterministicTestCipherBackend(),
        )
    with pytest.raises(IsolatedTestPathError):
        GoogleAuthManager(
            credentials_path=test_root / "credentials" / "google_credentials.json",
            token_path=rogue_root / "google_token.json",
            logger=test_logger,
            token_cipher_backend=_DeterministicTestCipherBackend(),
        )

    assert not (rogue_root / "collector.db").exists()
    assert not (rogue_root / "shots").exists()
    assert not (rogue_root / "collector.log").exists()

    # 2. Direct construction targeting inside test_root works cleanly
    ok_db = ProductDatabase(test_root / "data" / "direct.db")
    ok_shots = ScreenshotManager(test_root / "output" / "screenshots", test_logger, base_dir=test_root)
    ok_tok = SecureGoogleTokenStore(
        test_root / "credentials" / "direct_tok.json",
        backend=_DeterministicTestCipherBackend(),
    )
    ok_auth = GoogleAuthManager(
        credentials_path=test_root / "credentials" / "direct_cred.json",
        token_path=test_root / "credentials" / "direct_tok.json",
        logger=test_logger,
        token_cipher_backend=_DeterministicTestCipherBackend(),
    )
    assert ok_auth.test_mode is True
    assert ok_shots.get_keyword_directory("gamis") == (test_root / "output" / "screenshots" / "gamis").resolve()
    assert ok_db.db_path == (test_root / "data" / "direct.db").resolve()
    assert ok_tok.token_path == (test_root / "credentials" / "direct_tok.json").resolve()


def test_raw_path_validation_before_canonicalization_and_parent_symlinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catch symlinks/junctions in parent dirs, internal components, `..` traversal, and imports BEFORE `.resolve()`."""
    fake_local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_appdata))
    monkeypatch.delenv(TEST_MODE_ENV_VAR, raising=False)
    monkeypatch.delenv(TEST_DATA_DIR_ENV_VAR, raising=False)

    prod_root = (fake_local_appdata / APP_DATA_FOLDER_NAME).resolve()
    test_root = (fake_local_appdata / APP_DATA_TEST_FOLDER_NAME).resolve()
    prod_cfg = AppConfig.for_desktop(user_data_dir=prod_root, test_mode=False)
    prod_cfg.google_credentials_path.parent.mkdir(parents=True, exist_ok=True)
    prod_cfg.google_credentials_path.write_text('{"installed":{"client_id":"prod-123"}}', encoding="utf-8")
    prod_cfg.session_dir.mkdir(parents=True, exist_ok=True)
    prod_cfg.storage_state_path.write_text('{"cookies":[],"origins":[]}', encoding="utf-8")

    test_cfg_svc = ConfigService(test_mode=True)
    test_cfg = test_cfg_svc.get_config()
    test_logger = setup_logger(test_cfg.log_file, logger_name="raw_path_val_test", test_mode=True, allowed_root_dir=test_cfg.base_dir)

    # Create decoy folders/files that will simulate reparse points BEFORE `.resolve()` canonicalizes them
    link_parent = test_root / "link_parent"
    inner_link = test_root / "output" / "inner_link"
    link_parent.mkdir(parents=True, exist_ok=True)
    inner_link.mkdir(parents=True, exist_ok=True)
    raw_with_link_and_dotdot = test_root / "output" / "inner_link" / ".." / "clean_shots"
    import_parent_link = tmp_path / "import_link_parent"
    import_parent_link.mkdir(parents=True, exist_ok=True)
    linked_cred = import_parent_link / "google_credentials.json"
    linked_cred.write_text('{"installed":{"client_id":"111-ok.apps.googleusercontent.com","client_secret":"GOCSPX-TEST123"}}', encoding="utf-8")
    linked_state = import_parent_link / "storage_state.json"
    linked_state.write_text('{"cookies":[],"origins":[]}', encoding="utf-8")

    flagged_nodes = {
        os.path.normcase(str(link_parent)),
        os.path.normcase(str(inner_link)),
        os.path.normcase(str(import_parent_link)),
    }
    import utils.paths as paths_mod

    orig_is_reparse = paths_mod.is_reparse_point_or_symlink
    monkeypatch.setattr(
        paths_mod,
        "is_reparse_point_or_symlink",
        lambda p: True if os.path.normcase(str(p)) in flagged_nodes else orig_is_reparse(p),
    )

    # Even if `Path.resolve()` canonicalizes `link_parent/collector.db` to an allowed path inside test_root,
    # pre-resolve raw component check MUST reject it!
    from utils.paths import assert_path_within_test_root

    with pytest.raises(IsolatedTestPathError, match="symlink/junction"):
        assert_path_within_test_root(link_parent / "collector.db", test_root, context="db_path")

    # Even when `os.path.abspath` would collapse `inner_link/..` away, uncollapsed scan rejects `inner_link`
    with pytest.raises(IsolatedTestPathError, match="symlink/junction"):
        assert_path_within_test_root(raw_with_link_and_dotdot, test_root, context="screenshot_dir")

    # ConfigService.update_settings rejects raw screenshot_dir containing reparse component before `.resolve()`
    with pytest.raises(IsolatedTestPathError):
        test_cfg_svc.update_settings(screenshot_dir=raw_with_link_and_dotdot)
    assert "clean_shots" not in (
        test_cfg.env_file_path.read_text(encoding="utf-8") if test_cfg.env_file_path.exists() else ""
    )

    # AppConfig._from_mapping catches DB_PATH via internal symlink before `.resolve()`
    (test_root / ".env").write_text(f"DB_PATH={link_parent / 'collector.db'}\n", encoding="utf-8")
    with pytest.raises(IsolatedTestPathError):
        AppConfig.for_desktop(test_mode=True)
    (test_root / ".env").unlink(missing_ok=True)

    # Import via symlink/junction parent directory MUST fail closed in both AuthManager & SessionManager
    auth_mgr = GoogleAuthManager(
        credentials_path=test_cfg.google_credentials_path,
        token_path=test_cfg.google_token_path,
        logger=test_logger,
        test_mode=True,
        allowed_root_dir=test_cfg.base_dir,
    )
    with pytest.raises(SessionSecurityError):
        auth_mgr.import_credentials_file(linked_cred)

    sess_mgr = SessionManager(config=test_cfg, logger=test_logger)
    with pytest.raises(SessionSecurityError):
        sess_mgr.import_storage_state(linked_state)

    # Belt-and-suspenders: even WITHOUT reparse flag, if parent resolve() lands inside production, reject it!
    monkeypatch.setattr(paths_mod, "is_reparse_point_or_symlink", orig_is_reparse)
    orig_resolve = Path.resolve

    def _mock_parent_resolves_to_prod(self_path: Path, *args, **kwargs) -> Path:
        if os.path.normcase(str(self_path)) == os.path.normcase(str(linked_cred)):
            return prod_cfg.google_credentials_path
        if os.path.normcase(str(self_path)) == os.path.normcase(str(linked_state)):
            return prod_cfg.storage_state_path
        return orig_resolve(self_path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", _mock_parent_resolves_to_prod)
    with pytest.raises(IsolatedTestPathError):
        auth_mgr.import_credentials_file(linked_cred)
    with pytest.raises(IsolatedTestPathError):
        sess_mgr.import_storage_state(linked_state)


def test_show_paths_corrupt_oauth_refresh_token_preservation_and_rmtree_recheck(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Cover --show-paths with corrupt OAuth JSON, test-mode refresh token preservation, and TOCTOU re-checks."""
    fake_local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_appdata))
    monkeypatch.delenv(TEST_MODE_ENV_VAR, raising=False)
    monkeypatch.delenv(TEST_DATA_DIR_ENV_VAR, raising=False)

    prod_root = (fake_local_appdata / APP_DATA_FOLDER_NAME).resolve()
    prod_cfg = AppConfig.for_desktop(user_data_dir=prod_root, test_mode=False)
    prod_cfg.google_token_path.parent.mkdir(parents=True, exist_ok=True)
    prod_cfg.google_token_path.write_bytes(b"PROD_TOKEN_SENTINEL_UNTOUCHED")
    prod_tok_sha = hashlib.sha256(prod_cfg.google_token_path.read_bytes()).hexdigest()

    test_cfg = AppConfig.for_desktop(test_mode=True)
    test_cfg.validate()
    assert test_cfg.google_oauth_config_path is not None

    # 1. --show-paths with corrupt OAuth JSON reports Invalid / Error without crashing or leaking secrets
    test_cfg.google_oauth_config_path.parent.mkdir(parents=True, exist_ok=True)
    test_cfg.google_oauth_config_path.write_text("{corrupt-json-GOCSPX-DO_NOT_LEAK", encoding="utf-8")
    rc = cli_main(["--test-mode", "--show-paths"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Invalid / Error" in out
    assert "GOCSPX-DO_NOT_LEAK" not in out

    # Replace with valid test OAuth client config for refresh tests
    valid_test_oauth = {
        "installed": {
            "client_id": "111222-test-refresh.apps.googleusercontent.com",
            "client_secret": "GOCSPX-TEST_REFRESH_SECRET",
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://127.0.0.1"],
        }
    }
    test_cfg.google_oauth_config_path.write_text(json.dumps(valid_test_oauth), encoding="utf-8")

    # 2. Refresh token preservation in GoogleAuthManager(..., test_mode=True) without network calls
    test_logger = setup_logger(
        test_cfg.log_file,
        logger_name="refresh_pres_test",
        test_mode=True,
        allowed_root_dir=test_cfg.base_dir,
    )
    backend = _DeterministicTestCipherBackend()
    auth_mgr = GoogleAuthManager(
        credentials_path=test_cfg.google_credentials_path,
        token_path=test_cfg.google_token_path,
        logger=test_logger,
        bundled_oauth_path=test_cfg.google_oauth_config_path,
        token_cipher_backend=backend,
        test_mode=True,
        allowed_root_dir=test_cfg.base_dir,
    )
    from google.oauth2.credentials import Credentials

    seed_creds = Credentials(
        token="ya29.TEST_INITIAL_ACCESS",
        refresh_token="1//TEST_PRESERVED_RT_999",
        token_uri="https://oauth2.googleapis.com/token",
        client_id="111222-test-refresh.apps.googleusercontent.com",
        client_secret="GOCSPX-TEST_REFRESH_SECRET",
        scopes=list(auth_mgr.scopes),
    )
    auth_mgr._save_token_securely(seed_creds)

    # Simulate re-login returning an access token WITHOUT a new refresh_token (Google prompt omitted)
    new_creds_no_rt = Credentials(
        token="ya29.TEST_NEW_ACCESS_ONLY",
        refresh_token=None,
        token_uri="https://oauth2.googleapis.com/token",
        client_id="111222-test-refresh.apps.googleusercontent.com",
        client_secret="GOCSPX-TEST_REFRESH_SECRET",
        scopes=list(auth_mgr.scopes),
    )
    # Stub previous refresh verification offline (zero live HTTP requests)
    monkeypatch.setattr(auth_mgr, "_verify_reusable_refresh_token", lambda _prev: None)
    prev_creds = auth_mgr._load_raw_token_credentials()
    resolved_cfg = auth_mgr.resolve_client_config()
    merged = auth_mgr._resolve_relogin_refresh_token(
        new_creds=new_creds_no_rt,
        previous_creds=prev_creds,
        resolved=resolved_cfg,
    )
    auth_mgr._save_token_securely(merged)
    reloaded = auth_mgr._load_raw_token_credentials()
    assert reloaded is not None
    assert reloaded.refresh_token == "1//TEST_PRESERVED_RT_999"
    assert reloaded.token == "ya29.TEST_NEW_ACCESS_ONLY"

    # Also test expired token refresh path saves updated token and keeps refresh_token intact offline
    monkeypatch.setattr(
        Credentials,
        "refresh",
        lambda self, _req: setattr(self, "token", "ya29.TEST_AUTO_REFRESHED_ACCESS"),
    )
    monkeypatch.setattr(Credentials, "valid", property(lambda _self: False))
    monkeypatch.setattr(Credentials, "expired", property(lambda _self: True))
    refreshed = auth_mgr.get_valid_credentials()
    assert refreshed.token == "ya29.TEST_AUTO_REFRESHED_ACCESS"
    assert refreshed.refresh_token == "1//TEST_PRESERVED_RT_999"
    assert hashlib.sha256(prod_cfg.google_token_path.read_bytes()).hexdigest() == prod_tok_sha

    # 3. TOCTOU re-check test in _safe_rmtree_no_follow: flip target dir to reparse right before rmdir/unlink
    import browser.session_manager as sm_mod

    sess_mgr = SessionManager(config=test_cfg, logger=test_logger)
    race_sub = test_cfg.browser_profile_dir / "race_sub"
    race_sub.mkdir(parents=True, exist_ok=True)
    race_file = race_sub / "keep.txt"
    race_file.write_text("sensitive", encoding="utf-8")

    # Allow initial tree scan & DirEntry check to succeed, then simulate symlink swap right before unlink
    race_checks = {"count": 0}
    orig_sm_reparse = sm_mod.is_reparse_point_or_symlink

    def _simulated_mid_delete_swap(p: Path) -> bool:
        if os.path.normcase(str(p)) == os.path.normcase(str(race_file)):
            race_checks["count"] += 1
            # First check during DirEntry inspection passes; 2nd re-check right before unlink catches swap
            return race_checks["count"] >= 2
        return orig_sm_reparse(p)

    monkeypatch.setattr(sm_mod, "is_reparse_point_or_symlink", _simulated_mid_delete_swap)
    with pytest.raises(SessionSecurityError, match="symlink/junction"):
        sess_mgr.reset_session()
    assert race_file.exists()
    assert race_file.read_text(encoding="utf-8") == "sensitive"
    assert hashlib.sha256(prod_cfg.google_token_path.read_bytes()).hexdigest() == prod_tok_sha
