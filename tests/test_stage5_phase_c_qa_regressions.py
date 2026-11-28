"""Final QA (Fase C) regression tests verifying bug fixes across logging, SQLite concurrency, cancellation state, and startup."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QMessageBox

import app_gui
from config import AppConfig
from database.db import ProductDatabase, ProductRecord
from services.collector_service import CollectorCallbacks, CollectorService
from services.config_service import ConfigService
from services.google_service import GoogleService
from services.session_service import SessionService
from tests.test_stage3_product_collector import _MockOfferCard, _MockProductOfferPage
from utils.logger import setup_logger


def test_file_logger_redacts_tokens_secrets_and_cookies_on_disk(tmp_path: Path) -> None:
    """Regression Bug #1: Ensure disk log file (`collector.log`) redacts raw secrets even if caller did not sanitize."""
    log_path = tmp_path / "logs" / "qa_redaction.log"
    logger = setup_logger(
        log_file=log_path,
        level="INFO",
        logger_name="test_qa_file_redaction",
        console_output=False,
    )

    raw_leak = (
        'Unhandled crash Bearer ya29.RAW_TOKEN_9999 '
        'refresh="refresh_token":"1//RAW_REFRESH_8888" '
        'secret=GOCSPX-RAW_CLIENT_SECRET_7777 '
        'cookie SPC_EC=RAW_SHOPEE_COOKIE_6666 '
        '"password":"MyPlainPassword123"'
    )
    logger.error(raw_leak)
    for h in logger.handlers:
        h.flush()

    disk_text = log_path.read_text(encoding="utf-8")
    assert "RAW_TOKEN_9999" not in disk_text
    assert "RAW_REFRESH_8888" not in disk_text
    assert "RAW_CLIENT_SECRET_7777" not in disk_text
    assert "RAW_SHOPEE_COOKIE_6666" not in disk_text
    assert "MyPlainPassword123" not in disk_text
    assert "[REDACTED]" in disk_text


def test_sqlite_concurrent_worker_writes_and_gui_reads_without_lock_errors(
    tmp_path: Path,
) -> None:
    """Regression Bug #2: Verify concurrent SQLite writes and paginated queries succeed cleanly under WAL + busy_timeout."""
    db = ProductDatabase(tmp_path / "concurrent_qa.db")
    errors: list[Exception] = []

    def _writer() -> None:
        try:
            for idx in range(1, 35):
                row_id = db.insert_product(
                    ProductRecord(
                        keyword="sepatu",
                        product_title=f"Sepatu Concurrent QA #{idx}",
                        product_id=f"shopee:1:{5000 + idx}",
                        collection_status="collected",
                        link_status="pending",
                    )
                )
                db.update_product(
                    row_id,
                    affiliate_link=f"https://s.shopee.co.id/qaConc{idx:03d}",
                    link_status="verified",
                )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def _reader() -> None:
        try:
            for _ in range(35):
                db.query_products(search_query="Concurrent", limit=15, offset=0)
                db.get_distinct_filter_options()
                db.list_unsynced_products()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    t_write = threading.Thread(target=_writer)
    t_read_1 = threading.Thread(target=_reader)
    t_read_2 = threading.Thread(target=_reader)

    t_write.start()
    t_read_1.start()
    t_read_2.start()

    t_write.join(timeout=10.0)
    t_read_1.join(timeout=10.0)
    t_read_2.join(timeout=10.0)

    assert errors == []
    assert db.count_products() == 34


def test_review_rejection_marks_collection_status_cancelled_and_skips_drive(
    tmp_path: Path,
) -> None:
    """Regression Bug #3: Cancelled/rejected review rows must have collection_status='cancelled' and drive_status='skipped'."""
    cfg_svc = ConfigService(user_data_dir=tmp_path / "CancelStatusQA")
    cfg = cfg_svc.get_config()
    logger = setup_logger(cfg.log_file, logger_name="test_qa_cancel_state", console_output=False)
    db = ProductDatabase(cfg.db_path)
    sess_svc = SessionService(cfg_svc, logger)
    google_svc = GoogleService(cfg_svc, db, logger)

    seed = tmp_path / "s.json"
    seed.write_text(
        json.dumps(
            {
                "cookies": [
                    {"name": "sid", "value": "v", "domain": ".shopee.co.id", "path": "/"}
                ],
                "origins": [],
            }
        ),
        encoding="utf-8",
    )
    sess_svc.import_storage_state(seed)

    class _StubBrowser:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def __enter__(self) -> "_StubBrowser":
            return self

        def __exit__(self, *_a: Any, **_kw: Any) -> None:
            return None

        def verify_shopee_offer_access(self) -> _MockProductOfferPage:
            return _MockProductOfferPage(
                cards=[
                    _MockOfferCard(
                        "Tas Selempang Batal QA",
                        shop_id=9,
                        item_id=404,
                        short_link="https://s.shopee.co.id/unused404",
                    )
                ]
            )

    collector_svc = CollectorService(
        config_service=cfg_svc,
        db=db,
        session_service=sess_svc,
        google_service=google_svc,
        logger=logger,
        browser_session_cls=_StubBrowser,  # type: ignore[arg-type]
    )

    def _reject_immediately(_items: Any) -> None:
        collector_svc.submit_review_decision(False)

    res = collector_svc.run_collection(
        "tas",
        1,
        callbacks=CollectorCallbacks(on_review_required=_reject_immediately),
    )
    assert res.review_status == "Cancelled by Admin"

    rows = db.list_products(keyword="tas")
    assert len(rows) == 1
    assert rows[0].collection_status == "cancelled"
    assert rows[0].status == "cancelled"
    assert rows[0].link_status == "cancelled"
    assert rows[0].drive_status == "skipped"
    assert rows[0].sheets_status == "skipped"

    # Filtering by collection_status='collected' MUST NOT include rejected review items!
    collected_only, total_collected = db.query_products(
        collection_status_filter="collected"
    )
    assert total_collected == 0
    assert collected_only == []


def test_atomic_google_meta_session_refresh_and_windowed_startup_error_handling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression Bug #4: Verify atomic google_meta.json write, SessionManager.refresh_config, and safe GUI startup error."""
    user_dir = tmp_path / "StartupAndMetaQA"
    cfg_svc = ConfigService(user_data_dir=user_dir)
    cfg = cfg_svc.get_config()
    logger = setup_logger(cfg.log_file, logger_name="test_qa_meta_startup", console_output=False)
    db = ProductDatabase(cfg.db_path)
    sess_svc = SessionService(cfg_svc, logger)
    google_svc = GoogleService(cfg_svc, db, logger)

    # 1. Atomic google_meta.json write leaves zero .tmp_gmeta_* files behind
    google_svc.manager.record_operational_timestamps(
        validated_at="2026-11-28 23:30:00",
        synced_at="2026-11-28 23:31:00",
    )
    assert google_svc.manager.meta_path.exists()
    leftovers = list(google_svc.manager.meta_path.parent.glob(".tmp_gmeta_*"))
    assert leftovers == []

    # 2. SessionManager.refresh_config updates cached session paths cleanly
    alt_base = tmp_path / "AltSessionBase"
    alt_cfg = AppConfig.for_desktop(user_data_dir=alt_base)
    sess_svc._on_config_updated(alt_cfg)
    assert sess_svc.session_manager.session_dir == alt_cfg.session_dir
    assert sess_svc.session_manager.storage_state_path == alt_cfg.storage_state_path

    # 3. Corrupted .env on startup returns exit code 1 cleanly with sanitized QMessageBox instead of unhandled crash
    bad_user_dir = tmp_path / "CorruptedEnvUserDir"
    bad_user_dir.mkdir(parents=True, exist_ok=True)
    (bad_user_dir / ".env").write_text(
        "HEADLESS=not_a_valid_boolean_ya29.LEAKED_STARTUP_TOKEN\n",
        encoding="utf-8",
    )

    shown_dialogs: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        lambda _parent, title, text: shown_dialogs.append((str(title), str(text))),
    )

    exit_code = app_gui.main(["--user-data-dir", str(bad_user_dir)])
    assert exit_code == 1
    assert len(shown_dialogs) == 1
    assert "LEAKED_STARTUP_TOKEN" not in shown_dialogs[0][1]
