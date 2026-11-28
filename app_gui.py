"""Windows Desktop GUI entry point for Shopee Affiliate Product Collector."""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from database.db import ProductDatabase
from gui import APP_TITLE
from gui.log_bridge import attach_gui_log_bridge
from gui.main_window import MainWindow
from gui.theme import ThemeManager
from services.collector_service import CollectorService
from services.config_service import ConfigService
from services.google_service import GoogleService
from services.session_service import SessionService
from utils.logger import setup_logger


def _ensure_safe_std_streams() -> None:
    """Ensure sys.stdout and sys.stderr are non-None when packaged with --windowed."""
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    if sys.stderr is None:
        sys.stderr = io.StringIO()


def parse_gui_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=f"{APP_TITLE} — Desktop GUI")
    parser.add_argument(
        "--user-data-dir",
        type=str,
        default="",
        help="Opsional: direktori data kustom (default: %%LOCALAPPDATA%%\\ShopeeAffiliateCollector).",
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
) -> MainWindow:
    """Initialize Desktop services, attach GUI log bridge, and construct MainWindow."""
    config_service = ConfigService(user_data_dir=user_data_dir)
    cfg = config_service.get_config()

    logger = setup_logger(
        log_file=cfg.log_file,
        level=cfg.log_level,
        logger_name="shopee_collector_gui",
        console_output=True,
    )
    log_bridge = attach_gui_log_bridge(logger)

    db = ProductDatabase(cfg.db_path)
    session_service = SessionService(config_service=config_service, logger=logger)
    google_service = GoogleService(config_service=config_service, db=db, logger=logger)
    collector_service = CollectorService(
        config_service=config_service,
        db=db,
        session_service=session_service,
        google_service=google_service,
        logger=logger,
    )

    active_theme = theme_manager or ThemeManager("dark")
    window = MainWindow(
        config_service=config_service,
        session_service=session_service,
        google_service=google_service,
        collector_service=collector_service,
        theme_manager=active_theme,
        log_bridge=log_bridge,
    )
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

    custom_dir = Path(args.user_data_dir).resolve() if args.user_data_dir.strip() else None
    window = create_main_window(user_data_dir=custom_dir, theme_manager=theme_manager)
    window.show()

    if args.smoke_test_ms > 0:
        QTimer.singleShot(args.smoke_test_ms, app.quit)

    if owns_app:
        return int(app.exec())
    return 0


if __name__ == "__main__":
    sys.exit(main())
