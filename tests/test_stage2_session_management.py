"""Automated tests for Stage 2 local Session Management and Collector auth guards."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import main as main_module
from browser.session_manager import (
    SessionManager,
    assert_not_session_artifact,
    inspect_url_and_dom_auth,
    resolve_chromium_channel,
)
from config import AppConfig
from database.db import ProductDatabase
from utils.cli import format_session_status
from utils.exceptions import (
    InvalidInputError,
    SessionExpiredError,
    SessionSecurityError,
    VerificationGateError,
)
from utils.logger import setup_logger


def _make_test_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[AppConfig, ProductDatabase, SessionManager]:
    monkeypatch.setenv("SESSION_DIR", str(tmp_path / "session"))
    monkeypatch.setenv("BROWSER_PROFILE_DIR", str(tmp_path / "session" / "browser_profile"))
    monkeypatch.setenv("STORAGE_STATE_PATH", str(tmp_path / "session" / "storage_state.json"))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "collector.db"))
    monkeypatch.setenv("LOG_FILE", str(tmp_path / "logs" / "collector.log"))
    monkeypatch.setenv("SCREENSHOT_DIR", str(tmp_path / "output" / "screenshots"))
    monkeypatch.setenv("SHOPEE_AFFILIATE_URL", "https://affiliate.shopee.co.id/offer/product_offer")

    cfg = AppConfig.from_env(base_dir=tmp_path)
    cfg.validate()
    logger = setup_logger(cfg.log_file, level="INFO", logger_name="test_session_mgr", console_output=False)
    db = ProductDatabase(cfg.db_path)
    mgr = SessionManager(config=cfg, logger=logger)
    return cfg, db, mgr


def test_import_local_storage_state_and_no_secret_leakage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, _db, mgr = _make_test_env(tmp_path, monkeypatch)

    secret_cookie_val = "SUPER_SECRET_SESSION_TOKEN_998877"
    secret_origin_val = "PRIVATE_LOCAL_STORAGE_VALUE_112233"
    sample_state = {
        "cookies": [
            {
                "name": "SPC_EC",
                "value": secret_cookie_val,
                "domain": ".shopee.co.id",
                "path": "/",
            }
        ],
        "origins": [
            {
                "origin": "https://affiliate.shopee.co.id",
                "localStorage": [{"name": "token", "value": secret_origin_val}],
            }
        ],
    }

    external_source = tmp_path / "my_local_state.json"
    external_source.write_text(json.dumps(sample_state), encoding="utf-8")

    mgr.import_storage_state(external_source)

    assert mgr.has_storage_state() is True
    assert mgr.get_active_mode() == "storage_state"

    # Verify cookies were NOT manipulated on disk
    saved_state = json.loads(cfg.storage_state_path.read_text(encoding="utf-8"))
    assert saved_state == sample_state

    # Verify status report and log file NEVER leak cookie/token values
    status_text = format_session_status(mgr.get_status(verify_online=False))
    log_text = cfg.log_file.read_text(encoding="utf-8")

    assert secret_cookie_val not in status_text
    assert secret_origin_val not in status_text
    assert "SPC_EC" not in status_text
    assert secret_cookie_val not in log_text
    assert secret_origin_val not in log_text


def test_reject_remote_or_invalid_storage_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cfg, _db, mgr = _make_test_env(tmp_path, monkeypatch)

    with pytest.raises(SessionSecurityError):
        mgr.import_storage_state("https://example.com/storage_state.json")

    with pytest.raises(SessionSecurityError):
        mgr.import_storage_state(r"\\remote-server\share\storage_state.json")

    bad_file = tmp_path / "bad_state.json"
    bad_file.write_text(json.dumps({"cookies": "not-a-list"}), encoding="utf-8")
    with pytest.raises(InvalidInputError):
        mgr.import_storage_state(bad_file)


def test_session_artifact_isolation_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, _db, _mgr = _make_test_env(tmp_path, monkeypatch)

    with pytest.raises(SessionSecurityError):
        assert_not_session_artifact(cfg.storage_state_path, cfg.session_dir)

    with pytest.raises(SessionSecurityError):
        assert_not_session_artifact(cfg.browser_profile_dir / "Cookies", cfg.session_dir)

    with pytest.raises(SessionSecurityError):
        assert_not_session_artifact(tmp_path / "backup_storage_state.json", cfg.session_dir)

    # Normal screenshot file outside session/ is allowed
    safe_png = cfg.screenshot_dir / "jaket_pria" / "product_001.png"
    safe_png.parent.mkdir(parents=True, exist_ok=True)
    safe_png.write_bytes(b"PNG")
    assert_not_session_artifact(safe_png, cfg.session_dir)


def test_url_and_dom_auth_detection_no_bypass() -> None:
    ok_res = inspect_url_and_dom_auth("https://affiliate.shopee.co.id/offer/product_offer")
    assert ok_res.authenticated is True
    assert ok_res.verification_blocked is False

    login_res = inspect_url_and_dom_auth("https://shopee.co.id/buyer/login?next=...")
    assert login_res.authenticated is False
    assert login_res.verification_blocked is False
    assert "Autentikasi diperlukan" in login_res.message

    captcha_res = inspect_url_and_dom_auth(
        "https://affiliate.shopee.co.id/verify/captcha", has_captcha_gate=True
    )
    assert captcha_res.authenticated is False
    assert captcha_res.verification_blocked is True
    assert "tanpa bypass" in captcha_res.message


def test_reset_session_preserves_gitkeep(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg, _db, mgr = _make_test_env(tmp_path, monkeypatch)

    (cfg.browser_profile_dir / "Default").mkdir(parents=True, exist_ok=True)
    (cfg.browser_profile_dir / "Default" / "Preferences").write_text("{}", encoding="utf-8")
    cfg.storage_state_path.write_text('{"cookies":[{"name":"a","value":"b","domain":".x","path":"/"}]}', encoding="utf-8")

    assert mgr.has_profile_session() is True
    assert mgr.has_storage_state() is True

    mgr.reset_session()

    assert mgr.has_profile_session() is False
    assert mgr.has_storage_state() is False
    assert (cfg.session_dir / ".gitkeep").exists()


def test_collector_halts_when_session_missing_or_expired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, db, mgr = _make_test_env(tmp_path, monkeypatch)
    logger = setup_logger(cfg.log_file, level="INFO", logger_name="test_halt", console_output=False)
    outputs: list[str] = []

    # 1. No session configured -> halts immediately before prompting or scraping
    code_missing = main_module.execute_collector_flow(
        config=cfg,
        db=db,
        session_manager=mgr,
        logger=logger,
        input_fn=lambda _: "unused",
        output_fn=outputs.append,
    )
    assert code_missing == 2
    assert any("AUTENTIKASI DIPERLUKAN" in line for line in outputs)

    # 2. Session exists locally, but live verification reports expired session -> halts cleanly
    sample_file = tmp_path / "valid_local.json"
    sample_file.write_text(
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
    mgr.import_storage_state(sample_file)

    class _ExpiredBrowserSessionStub:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def __enter__(self) -> "_ExpiredBrowserSessionStub":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def verify_shopee_offer_access(self) -> None:
            raise SessionExpiredError("Sesi kedaluwarsa atau belum login. Autentikasi diperlukan.")

    monkeypatch.setattr(main_module, "BrowserSession", _ExpiredBrowserSessionStub)

    admin_inputs = iter(
        [
            "Jaket pria",
            "10",
            "1",
        ]
    )
    expired_outputs: list[str] = []
    code_expired = main_module.execute_collector_flow(
        config=cfg,
        db=db,
        session_manager=mgr,
        logger=logger,
        input_fn=lambda _: next(admin_inputs),
        output_fn=expired_outputs.append,
    )
    assert code_expired == 2
    assert any("AUTENTIKASI DIPERLUKAN" in line for line in expired_outputs)

    # 3. Verification gate (CAPTCHA/OTP) -> halts immediately without bypass
    class _CaptchaGateStub(_ExpiredBrowserSessionStub):
        def verify_shopee_offer_access(self) -> None:
            raise VerificationGateError("CAPTCHA terdeteksi. Sistem berhenti tanpa bypass.")

    monkeypatch.setattr(main_module, "BrowserSession", _CaptchaGateStub)
    gate_inputs = iter(
        [
            "Sneakers",
            "5",
            "1",
        ]
    )
    gate_outputs: list[str] = []
    code_gate = main_module.execute_collector_flow(
        config=cfg,
        db=db,
        session_manager=mgr,
        logger=logger,
        input_fn=lambda _: next(gate_inputs),
        output_fn=gate_outputs.append,
    )
    assert code_gate == 2
    assert any("AUTENTIKASI DIPERLUKAN" in line for line in gate_outputs)


def test_interactive_session_menus_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, db, mgr = _make_test_env(tmp_path, monkeypatch)
    logger = setup_logger(cfg.log_file, level="INFO", logger_name="test_menus", console_output=False)

    state_file = tmp_path / "import_me.json"
    state_file.write_text(
        json.dumps(
            {
                "cookies": [
                    {"name": "c1", "value": "HIDDEN_VAL_777", "domain": ".shopee.co.id", "path": "/"}
                ],
                "origins": [],
            }
        ),
        encoding="utf-8",
    )

    # Menu sequence (Stage 4 7-option main menu):
    # [2] Session Configuration -> [2] Import storage state -> path -> [4] Back
    # [3] Session Status -> N (skip online check)
    # [6] Reset Session -> Y
    # [7] Exit
    menu_inputs = iter(["2", "2", str(state_file), "4", "3", "N", "6", "Y", "7"])
    captured: list[str] = []

    exit_code = main_module.run_interactive_menu(
        config=cfg,
        db=db,
        session_manager=mgr,
        logger=logger,
        input_fn=lambda _: next(menu_inputs),
        output_fn=captured.append,
    )
    assert exit_code == 0
    full_output = "\n".join(captured)
    assert "SESSION STATUS" in full_output
    assert "Local Playwright Storage State" in full_output
    assert "HIDDEN_VAL_777" not in full_output
    assert mgr.has_storage_state() is False  # Reset in step [4]


def test_gitignore_protects_session_and_storage_state() -> None:
    gitignore_path = Path(__file__).resolve().parents[1] / ".gitignore"
    content = gitignore_path.read_text(encoding="utf-8")
    assert "session/*" in content
    assert "!session/.gitkeep" in content
    assert "*storage_state*.json" in content


def test_chromium_channel_auto_fallback_when_bundled_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import browser.session_manager as sm_mod

    class _FakeChromium:
        def __init__(self, exec_path: Path) -> None:
            self.executable_path = str(exec_path)

    class _FakePW:
        def __init__(self, exec_path: Path) -> None:
            self.chromium = _FakeChromium(exec_path)

    missing_exec = tmp_path / "nonexistent_chromium.exe"
    monkeypatch.setattr(sm_mod, "_has_local_chrome", lambda: True)
    assert resolve_chromium_channel(_FakePW(missing_exec), preferred_channel="auto") == "chrome"  # type: ignore[arg-type]

    existing_exec = tmp_path / "bundled_chromium.exe"
    existing_exec.write_bytes(b"MZ")
    assert resolve_chromium_channel(_FakePW(existing_exec), preferred_channel="auto") is None  # type: ignore[arg-type]
