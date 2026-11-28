"""Unit and integration tests for Stage 1 project foundation."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from config import AppConfig
from database.db import ProductDatabase, ProductRecord, extract_product_identifier
from main import main
from utils.cli import collect_admin_input, format_process_summary, KeywordRunStats
from utils.exceptions import DuplicateProductError, InvalidInputError, InvalidURLError
from utils.logger import setup_logger
from utils.validator import (
    parse_keywords,
    slugify,
    validate_google_drive_folder_url,
    validate_google_sheets_url,
    validate_product_count,
)


def test_config_validation_and_directories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HEADLESS", "true")
    monkeypatch.setenv("NAVIGATION_TIMEOUT_MS", "25000")
    monkeypatch.setenv("CLEANUP_LOCAL_SCREENSHOTS", "false")
    monkeypatch.setenv("LOG_LEVEL", "INFO")

    cfg = AppConfig.from_env(base_dir=tmp_path)
    cfg.validate()

    assert cfg.headless is True
    assert cfg.navigation_timeout_ms == 25000
    assert cfg.cleanup_local_screenshots is False
    assert cfg.log_dir.exists()
    assert cfg.screenshot_dir.exists()


def test_validator_keywords_and_counts() -> None:
    kws = parse_keywords("Jaket pria, Sneakers, jaket pria , Parfum pria")
    assert kws == ["Jaket pria", "Sneakers", "Parfum pria"]
    assert slugify("Jaket Pria Oversize!!") == "jaket_pria_oversize"
    assert validate_product_count("20") == 20

    with pytest.raises(InvalidInputError):
        parse_keywords("   ,  ")
    with pytest.raises(InvalidInputError):
        validate_product_count("0")
    with pytest.raises(InvalidInputError):
        validate_product_count("abc")


def test_validator_google_urls() -> None:
    valid_sheet = "https://docs.google.com/spreadsheets/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms/edit#gid=0"
    valid_drive = "https://drive.google.com/drive/folders/1a2B3c4D5e6F7g8H9i0JkLmNoPqRsTuVw"

    assert validate_google_sheets_url(valid_sheet) == valid_sheet
    assert validate_google_drive_folder_url(valid_drive) == valid_drive

    with pytest.raises(InvalidURLError):
        validate_google_sheets_url("https://example.com/spreadsheets/d/1234567890123456")
    with pytest.raises(InvalidURLError):
        validate_google_drive_folder_url("https://docs.google.com/drive/folders/123456789012")


def test_sqlite_schema_and_deduplication(tmp_path: Path) -> None:
    db_file = tmp_path / "collector.db"
    db = ProductDatabase(db_file)

    # Verify base Stage 1 columns are preserved alongside safe Stage 3 migrations
    conn = sqlite3.connect(db_file)
    cols = [row[1] for row in conn.execute("PRAGMA table_info(products);").fetchall()]
    conn.close()
    assert cols[:8] == [
        "id",
        "keyword",
        "product_title",
        "affiliate_link",
        "screenshot_path",
        "screenshot_drive_link",
        "collected_at",
        "status",
    ]

    rec1 = ProductRecord(
        keyword="jaket pria",
        product_title="Jaket Boxy Pria",
        affiliate_link="https://s.shopee.co.id/abc123xyz",
        status="success",
    )
    pid = db.insert_product(
        rec1,
        source_url="https://shopee.co.id/Jaket-Boxy-Pria-i.112233.44556677",
    )
    assert pid == 1
    assert extract_product_identifier("https://shopee.co.id/Jaket-Boxy-Pria-i.112233.44556677") == "shopee:112233:44556677"

    # Duplicate by same Shopee item ID even with slightly modified title
    with pytest.raises(DuplicateProductError):
        db.insert_product(
            ProductRecord(
                keyword="fashion pria",
                product_title="Jaket Boxy Pria Original",
                affiliate_link="https://s.shopee.co.id/different",
            ),
            source_url="https://shopee.co.id/product/112233/44556677?sp_atk=999",
        )

    # Duplicate by same affiliate link
    with pytest.raises(DuplicateProductError):
        db.insert_product(
            ProductRecord(
                keyword="jaket pria",
                product_title="Produk Lain",
                affiliate_link="https://s.shopee.co.id/abc123xyz/",
            )
        )

    # Duplicate by same keyword + normalized product title
    with pytest.raises(DuplicateProductError):
        db.insert_product(
            ProductRecord(
                keyword="Jaket Pria",
                product_title="  jaket   boxy pria ",
            )
        )

    db.update_product(
        pid,
        screenshot_path="output/screenshots/jaket_pria/product_001.png",
        screenshot_drive_link="https://drive.google.com/file/d/1xyz/view",
    )
    fetched = db.get_product_by_id(pid)
    assert fetched is not None
    assert fetched.screenshot_drive_link == "https://drive.google.com/file/d/1xyz/view"
    assert db.count_products(keyword="Jaket Pria") == 1


def test_cli_multi_keyword_with_reprompt() -> None:
    responses = iter(
        [
            "Jaket pria, Sneakers",
            "N",
            "0",  # invalid count -> triggers reprompt
            "20",
            "15",
            "https://invalid-url",  # invalid sheets url -> triggers reprompt
            "https://docs.google.com/spreadsheets/d/1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms/edit",
            "https://drive.google.com/drive/folders/1a2B3c4D5e6F7g8H9i0JkLmNoPqRsTuVw",
            "Y",
        ]
    )
    outputs: list[str] = []

    job = collect_admin_input(
        max_products_per_keyword=100,
        input_fn=lambda _prompt: next(responses),
        output_fn=outputs.append,
    )
    assert job is not None
    assert len(job.tasks) == 2
    assert job.tasks[0].keyword == "Jaket pria"
    assert job.tasks[0].target_count == 20
    assert job.tasks[1].keyword == "Sneakers"
    assert job.tasks[1].target_count == 15
    assert any("[VALIDASI GAGAL]" in line for line in outputs)


def test_logger_and_main_check_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log_path = tmp_path / "logs" / "collector.log"
    logger = setup_logger(log_path, level="INFO", logger_name="test_collector", console_output=False)
    logger.info("Collector started")
    for h in logger.handlers:
        h.flush()

    content = log_path.read_text(encoding="utf-8")
    assert "[INFO] Collector started" in content

    monkeypatch.setenv("DB_PATH", str(tmp_path / "collector.db"))
    monkeypatch.setenv("LOG_FILE", str(tmp_path / "logs" / "main.log"))
    monkeypatch.setenv("SCREENSHOT_DIR", str(tmp_path / "output" / "screenshots"))
    exit_code = main(["--check-config"])
    assert exit_code == 0

    summary = format_process_summary(
        [KeywordRunStats(keyword="Jaket pria", target=20, processed=20, successful=15, failed=5, duplicates=2)],
        sheets_status="Connected",
        drive_status="Connected",
    )
    assert "PROCESS SUMMARY" in summary
    assert "Duplicates           : 2" in summary
