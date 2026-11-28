"""Automated packaging & security tests for Fase D Group 1: PyInstaller spec, frozen stream safety, and dist audit."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

import app_gui
import browser.session_manager as sm_mod
from playwright._impl._transport import _get_stderr_fileno


def test_windowed_null_stream_compatible_with_print_and_playwright(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify _WindowedNullStream works with print() AND Playwright _get_stderr_fileno() in --windowed mode."""
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    app_gui._ensure_safe_std_streams()
    assert sys.stdout is not None
    assert sys.stderr is not None

    # Standard print() must not fail
    print("Windowed mode test output")

    # Playwright's _get_stderr_fileno() must return None cleanly without raising AttributeError
    assert _get_stderr_fileno() is None


def test_frozen_browser_missing_message_never_references_dev_venv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify frozen EXE missing-browser message guides end users to Chrome/Edge without mentioning .venv."""
    monkeypatch.setattr(sm_mod, "is_frozen", lambda: True)
    msg = sm_mod._describe_playwright_launch_error(
        RuntimeError("Executable doesn't exist at C:\\foo\\playwright install")
    )
    assert ".venv" not in msg
    assert "Google Chrome" in msg or "Microsoft Edge" in msg

    msg_dist = sm_mod._describe_playwright_launch_error(
        RuntimeError("Chromium distribution 'msedge' is not found at C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe")
    )
    assert ".venv" not in msg_dist
    assert "Google Chrome" in msg_dist or "Microsoft Edge" in msg_dist


def test_verify_live_session_distinguishes_launch_error_from_navigation_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify SessionManager separates browser launch failures from post-launch navigation/network errors."""
    import json
    from contextlib import contextmanager
    from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError
    from config import AppConfig
    from utils.exceptions import CollectorNetworkError, CollectorTimeoutError
    from utils.logger import setup_logger

    cfg = AppConfig.for_desktop(user_data_dir=tmp_path / "udata")
    cfg.validate()
    cfg.ensure_directories()
    logger = setup_logger(cfg.log_file, level="INFO", logger_name="test_pw_diag", console_output=False)
    mgr = sm_mod.SessionManager(config=cfg, logger=logger)

    state_src = tmp_path / "dummy_state.json"
    state_src.write_text(
        json.dumps({"cookies": [{"name": "sid", "value": "SECRET_COOKIE_999", "domain": ".example.com", "path": "/"}], "origins": []}),
        encoding="utf-8",
    )
    mgr.import_storage_state(state_src)

    scenario = {"mode": "dns_fail"}

    class _FakePage:
        url = "https://example.com/"

        def goto(self, _url: str, **_kwargs: Any) -> Any:
            if scenario["mode"] == "dns_fail":
                raise PlaywrightError("Page.goto: net::ERR_NAME_NOT_RESOLVED at https://example.com/\nCall log:\n  - navigating")
            if scenario["mode"] == "nav_timeout":
                raise PlaywrightTimeoutError("Timeout 8000ms exceeded.")

            class _Resp:
                status = 200

            return _Resp()

        def locator(self, _sel: str) -> Any:
            class _Loc:
                def count(self) -> int:
                    return 0

            return _Loc()

    class _FakeContext:
        pages: list[Any] = []

        def set_default_navigation_timeout(self, _ms: int) -> None:
            pass

        def set_default_timeout(self, _ms: int) -> None:
            pass

        def new_page(self) -> _FakePage:
            return _FakePage()

        def close(self) -> None:
            pass

    class _FakeBrowser:
        def new_context(self, **_kwargs: Any) -> _FakeContext:
            return _FakeContext()

        def close(self) -> None:
            pass

    class _FakeChromium:
        executable_path = str(tmp_path / "missing_chromium.exe")

        def launch(self, **_kwargs: Any) -> _FakeBrowser:
            if scenario["mode"] == "launch_fail":
                raise PlaywrightError("BrowserType.launch: Executable doesn't exist at C:\\ms-playwright")
            return _FakeBrowser()

    class _FakePW:
        chromium = _FakeChromium()

    @contextmanager
    def _fake_sync_pw() -> Any:
        yield _FakePW()

    monkeypatch.setattr(sm_mod, "sync_playwright", _fake_sync_pw)
    monkeypatch.setattr(sm_mod, "_has_local_chrome", lambda: False)
    monkeypatch.setattr(sm_mod, "_has_local_msedge", lambda: True)

    # 1. Browser launches cleanly, then DNS fails during page.goto -> logs launch milestone + DNS code, NOT generic launch error
    scenario["mode"] = "dns_fail"
    with pytest.raises(CollectorNetworkError) as nav_exc:
        mgr.verify_live_session()
    assert "Browser berhasil dibuka" in str(nav_exc.value)
    log_content = cfg.log_file.read_text(encoding="utf-8")
    assert "Browser Playwright berhasil diluncurkan (channel: msedge, mode: storage_state)" in log_content
    assert "ERR_NAME_NOT_RESOLVED" in log_content
    assert "SECRET_COOKIE_999" not in log_content

    # 2. Navigation timeout records explicit timeout ms + target host after launch milestone
    scenario["mode"] = "nav_timeout"
    with pytest.raises(CollectorTimeoutError) as to_exc:
        mgr.verify_live_session()
    assert "timeout" in str(to_exc.value).lower()

    # 3. Actual browser launch failure reports missing browser without claiming browser opened
    scenario["mode"] = "launch_fail"
    monkeypatch.setattr(sm_mod, "is_frozen", lambda: True)
    with pytest.raises(CollectorNetworkError) as launch_exc:
        mgr.verify_live_session()
    assert "Browser berbasis Chromium belum ditemukan" in str(launch_exc.value)

    # 4. Successful navigation logs host + HTTP status without leaking secrets
    scenario["mode"] = "ok"
    res = mgr.verify_live_session()
    assert res.status_label == "Unverified Redirect"
    log_after = cfg.log_file.read_text(encoding="utf-8")
    assert "Navigasi halaman verifikasi selesai (host: example.com, http_status: 200)" in log_after
    assert "SECRET_COOKIE_999" not in log_after


def test_pyinstaller_spec_structure_and_dist_security_audit() -> None:
    """Verify shopee_product_collector.spec settings and audit dist/ output directory if built."""
    project_root = Path(__file__).resolve().parents[1]
    spec_file = project_root / "shopee_product_collector.spec"
    assert spec_file.exists(), "shopee_product_collector.spec wajib tersedia di root project."

    spec_text = spec_file.read_text(encoding="utf-8")
    assert '"app_gui.py"' in spec_text
    assert "exclude_binaries=True" in spec_text
    assert "console=False" in spec_text
    assert "upx=False" in spec_text

    required_hidden = (
        "google.oauth2.credentials",
        "google.auth.transport.requests",
        "google_auth_oauthlib.flow",
        "googleapiclient.discovery",
        "googleapiclient.http",
    )
    for mod_name in required_hidden:
        assert mod_name in spec_text, f"Hidden import wajib belum terdaftar di spec: {mod_name}"

    dist_app_dir = project_root / "dist" / "ShopeeAffiliateCollector"
    if dist_app_dir.exists():
        exe_path = dist_app_dir / "ShopeeAffiliateCollector.exe"
        assert exe_path.exists() and exe_path.is_file()

        forbidden_exact_names = {
            ".env",
            "collector.db",
            "google_credentials.json",
            "google_token.json",
            "storage_state.json",
            "session_meta.json",
            "google_meta.json",
        }
        forbidden_dir_names = {"browser_profile", ".pytest_cache", ".venv"}

        leaked_items: list[str] = []
        for entry in dist_app_dir.rglob("*"):
            low_name = entry.name.lower()
            if entry.is_dir() and low_name in forbidden_dir_names:
                leaked_items.append(str(entry.relative_to(dist_app_dir)))
            elif entry.is_file():
                if (
                    low_name in forbidden_exact_names
                    or low_name.endswith(".db")
                    or low_name.endswith(".db-wal")
                    or low_name.endswith(".cookies.json")
                    or (low_name.startswith("product_") and low_name.endswith(".png"))
                    or low_name == "collector.log"
                ):
                    leaked_items.append(str(entry.relative_to(dist_app_dir)))

        assert leaked_items == [], (
            f"Ditemukan artefak sensitif/runtime di dalam paket dist/: {leaked_items}"
        )
