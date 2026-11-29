"""Automated tests for Phase A: utils/paths.py, windowed logger, OAuth import/timeout, and Service Layer."""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from browser.session_manager import AuthCheckResult
from config import AppConfig
from database.db import ProductDatabase
from integrations.google_auth import GoogleAuthManager
from integrations.google_drive import GoogleDriveClient
from integrations.google_manager import GoogleIntegrationManager
from integrations.google_sheets import GoogleSheetsClient
from services import (
    CollectorCallbacks,
    CollectorService,
    ConfigService,
    GoogleService,
    ManualLinkPromptPayload,
    SessionService,
)
from tests.test_stage3_product_collector import _MockOfferCard, _MockProductOfferPage
from tests.test_stage4_google_integration import (
    SECRET_ACCESS_TOKEN,
    SECRET_CLIENT_VAL,
    _FakeCredentials,
    _MockDriveService,
    _MockSheetsService,
)
from utils.exceptions import GoogleAuthError, SessionSecurityError
from utils.logger import CallbackLogHandler, setup_logger
from utils.paths import (
    APP_DATA_FOLDER_NAME,
    get_bundle_dir,
    get_resource_path,
    get_user_data_dir,
    is_frozen,
)


def _make_oauth_json(client_id: str = "client-1.apps.googleusercontent.com") -> str:
    return json.dumps(
        {
            "installed": {
                "client_id": client_id,
                "project_id": "desktop-gui-test",
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "client_secret": SECRET_CLIENT_VAL,
                "redirect_uris": ["http://localhost"],
            }
        }
    )


def test_paths_dev_mode_and_mocked_pyinstaller_frozen_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Development mode
    assert is_frozen() is False
    project_root = Path(__file__).resolve().parents[1]
    assert get_bundle_dir() == project_root
    assert get_resource_path("README.md") == (project_root / "README.md").resolve()

    fake_local_appdata = tmp_path / "LocalAppData"
    monkeypatch.setenv("LOCALAPPDATA", str(fake_local_appdata))
    dev_user_dir = get_user_data_dir()
    if sys.platform == "win32":
        assert dev_user_dir == (fake_local_appdata / APP_DATA_FOLDER_NAME).resolve()
    assert dev_user_dir.exists()

    # 2. Mocked PyInstaller Frozen mode (sys.frozen = True, sys._MEIPASS)
    fake_meipass = tmp_path / "_MEI99999"
    fake_meipass.mkdir(parents=True, exist_ok=True)
    (fake_meipass / "assets").mkdir()

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(fake_meipass), raising=False)

    assert is_frozen() is True
    assert get_bundle_dir() == fake_meipass.resolve()
    assert get_resource_path("assets/icon.ico") == (fake_meipass / "assets" / "icon.ico").resolve()

    frozen_user_dir = get_user_data_dir()
    assert fake_meipass.resolve() not in frozen_user_dir.parents
    assert frozen_user_dir != fake_meipass.resolve()

    # 3. Safety guard: must reject user_data_dir inside _MEIPASS
    if sys.platform == "win32":
        monkeypatch.setenv("LOCALAPPDATA", str(fake_meipass / "nested"))
        with pytest.raises(RuntimeError):
            get_user_data_dir()


def test_desktop_config_isolation_and_config_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Simulate polluted developer os.environ to ensure Desktop config stays 100% isolated
    monkeypatch.setenv("DB_PATH", r"C:\DeveloperSecretWorkspace\collector.db")
    monkeypatch.setenv("GOOGLE_SPREADSHEET_ID", "DEV_WORKSPACE_SHEET_ID_DO_NOT_LEAK")

    desktop_root = tmp_path / "UserAppData" / "ShopeeAffiliateCollector"
    cfg_svc = ConfigService(user_data_dir=desktop_root)
    cfg = cfg_svc.get_config()

    assert cfg.base_dir == desktop_root.resolve()
    assert cfg.db_path == (desktop_root / "data" / "collector.db").resolve()
    assert cfg.session_dir == (desktop_root / "session").resolve()
    assert cfg.google_credentials_path == (desktop_root / "credentials" / "google_credentials.json").resolve()
    assert cfg.google_spreadsheet_id == ""  # Did NOT inherit polluted os.environ!

    notified_configs: list[AppConfig] = []
    cfg_svc.add_change_listener(notified_configs.append)

    updated = cfg_svc.update_settings(
        headless=True,
        browser_channel="chrome",
        cleanup_local_screenshots=True,
        max_products_per_keyword=120,
    )
    assert updated.headless is True
    assert updated.browser_channel == "chrome"
    assert updated.cleanup_local_screenshots is True
    assert updated.max_products_per_keyword == 120
    assert len(notified_configs) == 1

    cfg_after_sheet = cfg_svc.set_spreadsheet_id(
        "https://docs.google.com/spreadsheets/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms/edit"
    )
    assert cfg_after_sheet.google_spreadsheet_id == "1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms"
    # Verify os.environ was NOT overwritten by Desktop ConfigService
    assert os.environ["GOOGLE_SPREADSHEET_ID"] == "DEV_WORKSPACE_SHEET_ID_DO_NOT_LEAK"


import os


def test_windowed_logger_handles_none_stdout_and_custom_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Simulate PyInstaller --windowed where sys.stdout and sys.stderr are None
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    captured_ui_logs: list[tuple[str, str]] = []
    ui_handler = CallbackLogHandler(
        callback=lambda level, text: captured_ui_logs.append((level, text))
    )

    log_file = tmp_path / "logs" / "windowed.log"
    logger = setup_logger(
        log_file=log_file,
        level="INFO",
        logger_name="test_windowed_gui",
        console_output=True,  # Even with console_output=True, must NOT crash when stdout is None!
        extra_handlers=[ui_handler],
    )
    logger.info("GUI initialized cleanly")
    for h in logger.handlers:
        h.flush()

    assert "GUI initialized cleanly" in log_file.read_text(encoding="utf-8")
    assert len(captured_ui_logs) == 1
    assert captured_ui_logs[0][0] == "INFO"
    assert "GUI initialized cleanly" in captured_ui_logs[0][1]


def test_google_auth_import_credentials_and_oauth_timeout_handling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_file = tmp_path / "logs" / "gauth.log"
    logger = setup_logger(log_file, level="INFO", logger_name="test_gauth_p5", console_output=False)

    cred_dest = tmp_path / "appdata" / "credentials" / "google_credentials.json"
    token_dest = tmp_path / "appdata" / "credentials" / "google_token.json"
    auth_mgr = GoogleAuthManager(
        cred_dest,
        token_dest,
        logger,
        bundled_oauth_path=tmp_path / "no_bundled_oauth.json",
    )

    # Reject remote URL import
    with pytest.raises(SessionSecurityError):
        auth_mgr.import_credentials_file("https://evil.example/google_credentials.json")

    # Import Client 1 & seed a token
    src_client_1 = tmp_path / "downloads" / "client1.json"
    src_client_1.parent.mkdir(parents=True, exist_ok=True)
    src_client_1.write_text(_make_oauth_json("client-ONE.apps.googleusercontent.com"), encoding="utf-8")

    auth_mgr.import_credentials_file(src_client_1)
    assert cred_dest.exists()
    auth_mgr._save_token_securely(_FakeCredentials(valid=True, expired=False))
    assert token_dest.exists()

    # Importing a different OAuth Client ID automatically clears incompatible old token!
    src_client_2 = tmp_path / "downloads" / "client2.json"
    src_client_2.write_text(_make_oauth_json("client-TWO.apps.googleusercontent.com"), encoding="utf-8")
    auth_mgr.import_credentials_file(src_client_2)
    assert not token_dest.exists()

    # Verify zero secret leakage in logs
    log_content = log_file.read_text(encoding="utf-8")
    assert SECRET_CLIENT_VAL not in log_content
    assert SECRET_ACCESS_TOKEN not in log_content

    # Test OAuth local server timeout handling (TimeoutError and WSGITimeoutError)
    import google_auth_oauthlib.flow as flow_mod

    assert auth_mgr.resolve_client_config().source == "credentials_file"
    timeout_exc_factory = {"exc": TimeoutError("OAuth browser wait timed out")}

    class _TimeoutFlow:
        def run_local_server(self, **kwargs: Any) -> Any:
            assert kwargs.get("timeout_seconds") == 30
            raise timeout_exc_factory["exc"]

    monkeypatch.setattr(
        flow_mod.InstalledAppFlow,
        "from_client_secrets_file",
        lambda *_a, **_kw: _TimeoutFlow(),
    )
    monkeypatch.setattr(
        flow_mod.InstalledAppFlow,
        "from_client_config",
        lambda *_a, **_kw: _TimeoutFlow(),
    )
    with pytest.raises(GoogleAuthError, match="Waktu tunggu"):
        auth_mgr.connect_interactive(open_browser=False, timeout_seconds=30)

    timeout_exc_factory["exc"] = flow_mod.WSGITimeoutError(
        "Timed out waiting for response from authorization server"
    )
    with pytest.raises(GoogleAuthError, match="Waktu tunggu"):
        auth_mgr.connect_interactive(open_browser=False, timeout_seconds=30)


def test_session_service_threaded_login_gate(tmp_path: Path) -> None:
    desktop_dir = tmp_path / "DesktopData"
    cfg_svc = ConfigService(user_data_dir=desktop_dir)
    logger = setup_logger(
        cfg_svc.get_config().log_file,
        level="INFO",
        logger_name="test_sess_svc",
        console_output=False,
    )
    sess_svc = SessionService(cfg_svc, logger)

    # Mock configure_browser_profile_session to verify worker-to-GUI confirmation gate
    observed_threads: list[int] = []

    def _fake_configure_profile(
        input_fn: Any = None,
        output_fn: Any = None,
        confirm_callback: Any = None,
    ) -> AuthCheckResult:
        assert confirm_callback is not None
        observed_threads.append(threading.get_ident())
        approved = confirm_callback()
        observed_threads.append(threading.get_ident())
        return AuthCheckResult(
            authenticated=approved,
            verification_blocked=False,
            status_label="Authenticated" if approved else "Cancelled",
            message="OK",
        )

    sess_svc.session_manager.configure_browser_profile_session = _fake_configure_profile  # type: ignore[method-assign]

    ready_event = threading.Event()
    worker_result: list[AuthCheckResult] = []

    def _worker() -> None:
        res = sess_svc.run_interactive_profile_login(
            on_browser_ready=lambda _url: ready_event.set()
        )
        worker_result.append(res)

    t = threading.Thread(target=_worker)
    t.start()
    assert ready_event.wait(timeout=5.0)
    sess_svc.complete_interactive_login(confirmed=True)
    t.join(timeout=5.0)

    assert len(worker_result) == 1
    assert worker_result[0].authenticated is True
    assert observed_threads[0] == observed_threads[1]
    assert observed_threads[0] != threading.get_ident()


def test_collector_service_multithreaded_review_gate_manual_link_and_google_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desktop_dir = tmp_path / "DesktopCollectorApp"
    cfg_svc = ConfigService(user_data_dir=desktop_dir)
    cfg_svc.set_spreadsheet_id("1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms")
    cfg_svc.set_drive_folder_id("1a2B3c4D5e6F7g8H9i0JkLmNoPqRsTuVw")
    cfg = cfg_svc.get_config()

    logger = setup_logger(cfg.log_file, level="INFO", logger_name="test_coll_svc", console_output=False)
    db = ProductDatabase(cfg.db_path)
    sess_svc = SessionService(cfg_svc, logger)

    # Seed valid local storage_state into Desktop session directory
    seed_state = tmp_path / "valid_state.json"
    seed_state.write_text(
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
    sess_svc.import_storage_state(seed_state)

    # Setup mock GoogleService
    cred_src = tmp_path / "ext_cred.json"
    cred_src.write_text(_make_oauth_json(), encoding="utf-8")
    auth_mgr = GoogleAuthManager(cfg.google_credentials_path, cfg.google_token_path, logger)
    auth_mgr.import_credentials_file(cred_src)
    fake_creds = _FakeCredentials(valid=True, expired=False)
    auth_mgr._save_token_securely(fake_creds)
    monkeypatch.setattr(auth_mgr, "get_valid_credentials", lambda: fake_creds)

    d_svc = _MockDriveService()
    s_svc = _MockSheetsService()
    g_mgr = GoogleIntegrationManager(
        config=cfg_svc.get_config(),
        db=db,
        logger=logger,
        auth_manager=auth_mgr,
        drive_client=GoogleDriveClient(
            auth_mgr,
            cfg.screenshot_dir,
            cfg.session_dir,
            cfg.google_credentials_path.parent,
            logger,
            drive_service=d_svc,
        ),
        sheets_client=GoogleSheetsClient(auth_mgr, logger, sheets_service=s_svc),
    )
    google_svc = GoogleService(cfg_svc, db, logger, integration_manager=g_mgr)

    # Track thread IDs to prove Playwright session opens, runs, and closes on ONE worker thread!
    browser_thread_ids: list[int] = []
    cards = [
        _MockOfferCard(
            "Sepatu Lari Otomatis",
            shop_id=77,
            item_id=1001,
            short_link="https://s.shopee.co.id/guiAutoLink01",
        ),
        _MockOfferCard(
            "Sepatu Manual Link",
            shop_id=77,
            item_id=1002,
            short_link="",  # Triggers on_manual_link_required gate!
        ),
    ]
    mock_page = _MockProductOfferPage(cards=cards)

    class _ThreadVerifiedBrowserSession:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            self.enter_tid: int | None = None

        def __enter__(self) -> "_ThreadVerifiedBrowserSession":
            self.enter_tid = threading.get_ident()
            browser_thread_ids.append(self.enter_tid)
            return self

        def __exit__(self, *_a: Any) -> None:
            exit_tid = threading.get_ident()
            browser_thread_ids.append(exit_tid)
            assert exit_tid == self.enter_tid

        def verify_shopee_offer_access(self) -> _MockProductOfferPage:
            browser_thread_ids.append(threading.get_ident())
            return mock_page

    collector_svc = CollectorService(
        config_service=cfg_svc,
        db=db,
        session_service=sess_svc,
        google_service=google_svc,
        logger=logger,
        browser_session_cls=_ThreadVerifiedBrowserSession,  # type: ignore[arg-type]
    )

    review_arrived = threading.Event()
    manual_prompt_arrived = threading.Event()
    reviewed_titles: list[str] = []
    manual_prompts: list[ManualLinkPromptPayload] = []
    run_outcomes: list[Any] = []
    run_errors: list[BaseException] = []

    callbacks = CollectorCallbacks(
        on_review_required=lambda items: (
            reviewed_titles.extend(it.product_title for it in items),
            review_arrived.set(),
        ),
        on_manual_link_required=lambda payload: (
            manual_prompts.append(payload),
            manual_prompt_arrived.set(),
        ),
    )

    def _run_in_worker() -> None:
        try:
            res = collector_svc.run_collection("sepatu", 2, callbacks=callbacks)
            run_outcomes.append(res)
        except BaseException as exc:
            run_errors.append(exc)

    worker_thread = threading.Thread(target=_run_in_worker)
    worker_thread.start()

    # Main thread waits for Review Gate signal, inspects items, and approves!
    assert review_arrived.wait(timeout=5.0)
    assert reviewed_titles == ["Sepatu Lari Otomatis", "Sepatu Manual Link"]
    collector_svc.submit_review_decision(approved=True)

    # Main thread waits for Manual Link Gate on item #2 and supplies validated link!
    assert manual_prompt_arrived.wait(timeout=5.0)
    assert manual_prompts[0].product_title == "Sepatu Manual Link"
    valid_manual = collector_svc.validate_manual_link_candidate(
        "https://shope.ee/guiManual02",
        current_db_id=manual_prompts[0].db_id,
    )
    collector_svc.submit_manual_link_decision(valid_manual)

    worker_thread.join(timeout=5.0)
    assert not run_errors
    assert len(run_outcomes) == 1

    final_res = run_outcomes[0]
    assert final_res.review_status == "Approved"
    assert final_res.collected == 2
    assert final_res.links_verified == 2
    assert final_res.google_sync is not None
    assert final_res.google_sync.drive_uploaded == 2
    assert final_res.google_sync.sheets_written == 2

    # Verify Playwright browser session stayed strictly on the worker thread (not main thread)
    assert len(set(browser_thread_ids)) == 1
    assert browser_thread_ids[0] != threading.get_ident()

    # Verify screenshot path resolution inside isolated Desktop user_data_dir
    shot_file = collector_svc.resolve_screenshot_path(final_res.records[0].screenshot_path)
    assert shot_file is not None and shot_file.exists()


def test_collector_service_review_gate_cancellation(tmp_path: Path) -> None:
    desktop_dir = tmp_path / "DesktopCancelApp"
    cfg_svc = ConfigService(user_data_dir=desktop_dir)
    cfg = cfg_svc.get_config()
    logger = setup_logger(cfg.log_file, level="INFO", logger_name="test_coll_cancel", console_output=False)
    db = ProductDatabase(cfg.db_path)
    sess_svc = SessionService(cfg_svc, logger)

    seed_state = tmp_path / "state.json"
    seed_state.write_text(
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
    sess_svc.import_storage_state(seed_state)
    google_svc = GoogleService(cfg_svc, db, logger)

    mock_page = _MockProductOfferPage(
        cards=[
            _MockOfferCard(
                "Tas Batal Review",
                shop_id=12,
                item_id=88,
                short_link="https://s.shopee.co.id/neverUsed",
            )
        ]
    )

    class _StubSession:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def __enter__(self) -> "_StubSession":
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def verify_shopee_offer_access(self) -> _MockProductOfferPage:
            return mock_page

    collector_svc = CollectorService(
        config_service=cfg_svc,
        db=db,
        session_service=sess_svc,
        google_service=google_svc,
        logger=logger,
        browser_session_cls=_StubSession,  # type: ignore[arg-type]
    )

    gate_ready = threading.Event()
    results: list[Any] = []

    t = threading.Thread(
        target=lambda: results.append(
            collector_svc.run_collection(
                "tas wanita",
                1,
                callbacks=CollectorCallbacks(on_review_required=lambda _items: gate_ready.set()),
            )
        )
    )
    t.start()
    assert gate_ready.wait(timeout=5.0)
    collector_svc.submit_review_decision(approved=False)
    t.join(timeout=5.0)

    assert results[0].review_status == "Cancelled by Admin"
    assert results[0].links_verified == 0
    stored = collector_svc.list_products(keyword="tas wanita")
    assert len(stored) == 1
    assert stored[0].link_status == "cancelled"
    assert stored[0].affiliate_link == ""
