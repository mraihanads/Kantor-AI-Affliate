"""Windows Desktop GUI entry point for Shopee Affiliate Product Collector."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from database.db import ProductDatabase
from gui import APP_TITLE
from gui.log_bridge import attach_gui_log_bridge, sanitize_gui_log_text
from gui.main_window import MainWindow
from gui.theme import ThemeManager, ThemeMode
from services.collector_service import CollectorService
from services.config_service import ConfigService
from services.google_service import GoogleService
from services.session_service import SessionService
from utils.logger import setup_logger
from utils.paths import (
    assert_no_reparse_in_path_components,
    get_bundle_dir,
    is_frozen,
    is_test_mode,
)


class _WindowedNullStream:
    """No-op stream for PyInstaller --windowed mode compatible with print() and Playwright."""

    def write(self, _text: str) -> int:
        return 0

    def flush(self) -> None:
        return None


def _ensure_safe_std_streams() -> None:
    """Ensure sys.stdout and sys.stderr are safe when packaged with --windowed."""
    if sys.stdout is None:
        sys.stdout = _WindowedNullStream()  # type: ignore[assignment]
    if sys.stderr is None:
        sys.stderr = _WindowedNullStream()  # type: ignore[assignment]


def parse_gui_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=f"{APP_TITLE} — Desktop GUI")
    parser.add_argument(
        "--user-data-dir",
        type=str,
        default="",
        help="Opsional: direktori data kustom (default: %%LOCALAPPDATA%%\\ShopeeAffiliateCollector).",
    )
    parser.add_argument(
        "--test-mode",
        action="store_true",
        help="Aktifkan isolated test mode eksplisit (data terpisah di %%LOCALAPPDATA%%\\ShopeeAffiliateCollector_Test atau --test-data-dir).",
    )
    parser.add_argument(
        "--test-data-dir",
        type=str,
        default="",
        help="Opsional: direktori data khusus untuk isolated test mode (otomatis mengaktifkan --test-mode).",
    )
    parser.add_argument(
        "--smoke-test-ms",
        type=int,
        default=0,
        help="Opsional: tutup jendela otomatis setelah N milidetik untuk verifikasi startup.",
    )
    return parser.parse_args(argv)


def create_main_window(
    user_data_dir: Path | None = None,
    theme_manager: ThemeManager | None = None,
    *,
    test_mode: bool | None = None,
    test_data_dir: str | Path | None = None,
) -> MainWindow:
    """Initialize Desktop services, attach GUI log bridge, and construct MainWindow."""
    config_service = ConfigService(
        user_data_dir=user_data_dir,
        test_mode=test_mode,
        test_data_dir=test_data_dir,
    )
    cfg = config_service.get_config()

    logger = setup_logger(
        log_file=cfg.log_file,
        level=cfg.log_level,
        logger_name="shopee_collector_gui",
        console_output=True,
        test_mode=cfg.test_mode,
        allowed_root_dir=cfg.base_dir if cfg.test_mode else None,
    )
    log_bridge = attach_gui_log_bridge(logger)

    db = ProductDatabase(
        cfg.db_path,
        test_mode=cfg.test_mode,
        allowed_root_dir=cfg.base_dir if cfg.test_mode else None,
    )
    session_service = SessionService(config_service=config_service, logger=logger)
    google_service = GoogleService(config_service=config_service, db=db, logger=logger)
    collector_service = CollectorService(
        config_service=config_service,
        db=db,
        session_service=session_service,
        google_service=google_service,
        logger=logger,
    )

    persisted_mode: ThemeMode = (
        "light" if cfg.theme_mode == "light" else "dark"
    )
    active_theme = theme_manager or ThemeManager(persisted_mode)
    app_inst = QApplication.instance()
    if isinstance(app_inst, QApplication) and (
        theme_manager is None or cfg.env_file_path.exists()
    ):
        active_theme.apply(app_inst, persisted_mode)
    window = MainWindow(
        config_service=config_service,
        session_service=session_service,
        google_service=google_service,
        collector_service=collector_service,
        theme_manager=active_theme,
        log_bridge=log_bridge,
    )
    if cfg.test_mode:
        window.setWindowTitle(f"{window.windowTitle()} [ISOLATED TEST MODE]")
        logger.info(
            f"[ISOLATED TEST MODE] Desktop GUI initialized (Data Dir: {config_service.user_data_dir})"
        )
    else:
        logger.info(f"Desktop GUI initialized (Data Dir: {config_service.user_data_dir})")
    return window


def main(argv: list[str] | None = None) -> int:
    _ensure_safe_std_streams()
    args = parse_gui_args(argv)

    app = QApplication.instance()
    owns_app = False
    if not isinstance(app, QApplication):
        app = QApplication(sys.argv if argv is None else [sys.argv[0], *argv])
        owns_app = True

    app.setApplicationName(APP_TITLE)
    theme_manager = ThemeManager("dark")
    theme_manager.apply(app, "dark")

    raw_custom_dir = Path(args.user_data_dir.strip()).expanduser() if args.user_data_dir.strip() else None
    custom_test_dir = args.test_data_dir.strip() or None
    explicit_test_mode: bool | None = (
        True if (args.test_mode or custom_test_dir is not None) else None
    )
    try:
        resolved_test_mode = is_test_mode(explicit_test_mode)
        if resolved_test_mode and raw_custom_dir is not None:
            assert_no_reparse_in_path_components(raw_custom_dir, context="user_data_dir")
        if resolved_test_mode and custom_test_dir is not None:
            assert_no_reparse_in_path_components(Path(custom_test_dir).expanduser(), context="test_data_dir")
        custom_dir = raw_custom_dir.resolve() if raw_custom_dir is not None else None
        if custom_dir is not None and custom_test_dir is not None:
            if custom_dir != Path(custom_test_dir).expanduser().resolve():
                raise ValueError(
                    "Argumen ambigu: --user-data-dir dan --test-data-dir tidak boleh berbeda."
                )
        window = create_main_window(
            user_data_dir=custom_dir,
            theme_manager=theme_manager,
            test_mode=resolved_test_mode,
            test_data_dir=custom_test_dir,
        )
    except Exception as exc:  # noqa: BLE001
        safe_msg = sanitize_gui_log_text(exc)
        if args.smoke_test_ms <= 0:
            QMessageBox.critical(
                None,
                f"{APP_TITLE} — Startup Error",
                f"Aplikasi tidak dapat dimulai karena kendala konfigurasi atau penyimpanan lokal:\n\n{safe_msg}",
            )
        print(f"[STARTUP ERROR] {safe_msg}", file=sys.stderr)
        return 1
    window.show()

    if args.smoke_test_ms > 0:
        def _execute_smoke_checks() -> None:
            pages_visited: list[str] = []
            for key in ("dashboard", "collector", "products", "history", "session", "google", "settings"):
                window.navigate_to(key)
                pages_visited.append(window.current_page_key)

            window.apply_theme_mode("light", persist=True)
            light_persisted = window.config_service.get_config().theme_mode == "light"
            window.apply_theme_mode("dark", persist=True)
            dark_persisted = window.config_service.get_config().theme_mode == "dark"

            # Verify lazy Google & Playwright driver modules inside runtime/frozen bundle
            import google.auth.transport.requests  # noqa: F401
            import google.oauth2.credentials  # noqa: F401
            import google_auth_oauthlib.flow  # noqa: F401
            import googleapiclient.discovery  # noqa: F401
            import googleapiclient.http  # noqa: F401
            from playwright._impl._driver import compute_driver_executable

            drv_node, drv_cli = compute_driver_executable()
            cfg_now = window.config_service.get_config()
            report = {
                "frozen": is_frozen(),
                "bundle_dir": str(get_bundle_dir()),
                "executable": str(Path(sys.executable).resolve()),
                "user_data_dir": str(window.config_service.user_data_dir),
                "db_exists": cfg_now.db_path.exists(),
                "log_exists": cfg_now.log_file.exists(),
                "pages_visited": pages_visited,
                "light_persisted": light_persisted,
                "dark_persisted": dark_persisted,
                "playwright_node_exists": Path(drv_node).exists(),
                "playwright_cli_exists": Path(drv_cli).exists(),
            }
            (window.config_service.user_data_dir / "smoke_verification.json").write_text(
                json.dumps(report, indent=2),
                encoding="utf-8",
            )

        QTimer.singleShot(60, _execute_smoke_checks)
        QTimer.singleShot(
            max(200, args.smoke_test_ms),
            lambda: (window.close(), app.quit()),
        )

    if owns_app:
        return int(app.exec())
    return 0


if __name__ == "__main__":
    sys.exit(main())
