"""Entry point for Shopee Affiliate Product Collector (Stages 1-4)."""

from __future__ import annotations

import argparse
import logging
import sys
from typing import Callable

from browser.session import BrowserSession
from browser.session_manager import SessionManager
from collector.affiliate_link_collector import AffiliateLinkCollector
from collector.product_collector import ProductCollector
from collector.screenshot_manager import ScreenshotManager
from config import AppConfig
from database.db import ProductDatabase
from integrations.google_auth import sanitize_google_error
from integrations.google_manager import GoogleIntegrationManager
from integrations.google_oauth_config import (
    provision_test_oauth_config,
    resolve_oauth_client_config,
)
from utils.cli import (
    Stage3CollectorSummary,
    collect_stage3_collector_input,
    format_google_integration_status,
    format_session_status,
    format_stage3_summary,
    handle_google_configuration_menu,
    handle_google_integration_status_flow,
    handle_reset_session_flow,
    handle_session_configuration_menu,
    handle_session_status_flow,
    prompt_main_menu,
    prompt_manual_affiliate_link,
    prompt_product_review,
)
from utils.exceptions import (
    CollectorError,
    GoogleIntegrationError,
    LoginRequiredError,
    PlatformRestrictionError,
    ProductNotFoundError,
    SearchUnavailableError,
    SessionExpiredError,
    VerificationGateError,
)
from utils.logger import setup_logger
from utils.paths import IsolatedTestPathError


def parse_cli_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Shopee Affiliate Product Collector CLI"
    )
    parser.add_argument(
        "--check-config",
        action="store_true",
        help="Validasi konfigurasi, direktori, session manager, logging, dan database SQLite.",
    )
    parser.add_argument(
        "--session-status",
        action="store_true",
        help="Tampilkan status session lokal secara aman tanpa membuka menu interaktif.",
    )
    parser.add_argument(
        "--google-status",
        action="store_true",
        help="Tampilkan status integrasi Google OAuth, Sheets, dan Drive secara aman.",
    )
    parser.add_argument(
        "--retry-google-sync",
        action="store_true",
        help="Jalankan retry aman untuk produk lokal yang belum tersinkronisasi ke Google Drive/Sheets.",
    )
    parser.add_argument(
        "--reset-session",
        action="store_true",
        help="Hapus seluruh data session lokal secara langsung.",
    )
    parser.add_argument(
        "--list-products",
        action="store_true",
        help="Tampilkan daftar produk dan link affiliate yang tersimpan di collector.db.",
    )
    parser.add_argument(
        "--test-mode",
        action="store_true",
        help="Aktifkan isolated test mode eksplisit agar seluruh data runtime terpisah dari data produksi.",
    )
    parser.add_argument(
        "--test-data-dir",
        type=str,
        default="",
        help="Opsional: direktori root khusus untuk isolated test mode (otomatis mengaktifkan --test-mode).",
    )
    parser.add_argument(
        "--show-paths",
        action="store_true",
        help="Tampilkan seluruh path runtime yang aktif tanpa mengakses jaringan atau menampilkan kredensial.",
    )
    parser.add_argument(
        "--set-test-oauth-config",
        type=str,
        default="",
        help="Salin dan validasi file JSON OAuth Desktop Client khusus testing ke <test_root>/config/google_oauth_client.json (wajib dalam --test-mode).",
    )
    parser.add_argument(
        "--set-test-oauth-client-id",
        type=str,
        default="",
        help="Simpan GOOGLE_OAUTH_CLIENT_ID khusus testing ke <test_root>/config/google_oauth_client.json (wajib dalam --test-mode).",
    )
    return parser.parse_args(argv)


def execute_collector_flow(
    config: AppConfig,
    db: ProductDatabase,
    session_manager: SessionManager,
    logger: logging.Logger,
    google_manager: GoogleIntegrationManager | None = None,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> int:
    """Execute Stages 3-4 [1] Run Collector workflow end-to-end:
    1. Admin keyword & target count input + [1] Mulai / [2] Batal confirmation.
    2. Session readiness & live authentication validation.
    3. Product search, title collection, screenshot capture, and DB persistence.
    4. Interactive Product Review before affiliate link processing.
    5. Verified affiliate short link collection (with optional manual fallback).
    6. Google Drive screenshot upload & Google Sheets row append (when configured).
    7. Database status update & Summary output.
    """
    try:
        session_manager.ensure_ready_or_raise()
    except LoginRequiredError as exc:
        logger.error("Collector dihentikan: autentikasi diperlukan (sesi lokal belum tersedia).")
        output_fn(f"\n[AUTENTIKASI DIPERLUKAN] {exc}")
        return 2

    admin_req = collect_stage3_collector_input(
        max_products_per_keyword=config.max_products_per_keyword,
        input_fn=input_fn,
        output_fn=output_fn,
    )
    if admin_req is None:
        logger.info("Collector dibatalkan oleh admin pada tahap konfigurasi.")
        return 0

    logger.info("Collector started")
    summary = Stage3CollectorSummary(
        keyword=admin_req.keyword,
        target=admin_req.target_count,
    )

    screenshot_manager = ScreenshotManager(
        screenshot_root=config.screenshot_dir,
        logger=logger,
        base_dir=config.base_dir,
        session_dir=config.session_dir,
        test_mode=config.test_mode,
        allowed_root_dir=config.base_dir if config.test_mode else None,
    )
    product_collector = ProductCollector(
        config=config,
        db=db,
        session_manager=session_manager,
        screenshot_manager=screenshot_manager,
        logger=logger,
    )
    link_collector = AffiliateLinkCollector(
        session_manager=session_manager,
        db=db,
        logger=logger,
        action_timeout_ms=config.action_timeout_ms,
    )
    active_google_mgr = google_manager or GoogleIntegrationManager(
        config=config,
        db=db,
        logger=logger,
    )

    try:
        with BrowserSession(config, session_manager, logger) as runtime:
            offer_page = runtime.verify_shopee_offer_access()

            outcome = product_collector.collect(
                page=offer_page,
                raw_keyword=admin_req.keyword,
                raw_target_count=admin_req.target_count,
            )

            summary.inspected = outcome.inspected_count
            summary.collected = len(outcome.items)
            summary.duplicates_skipped = outcome.duplicates_skipped
            summary.failed = outcome.failed_cards
            summary.screenshots_saved = sum(
                1 for item in outcome.items if item.screenshot_status == "saved"
            )

            if not outcome.items:
                summary.review_status = "No New Products"
                output_fn(
                    "\n[INFO] Tidak ada produk baru yang dikumpulkan (hasil kosong atau seluruhnya duplikat)."
                )
                output_fn(format_stage3_summary(summary))
                return 0

            # Mandatory Review Gate before generating affiliate links
            approved = prompt_product_review(
                outcome.items,
                input_fn=input_fn,
                output_fn=output_fn,
            )
            if not approved:
                summary.review_status = "Cancelled by Admin"
                for item in outcome.items:
                    item.collection_status = "cancelled"
                    item.link_status = "cancelled"
                    if item.db_id is not None:
                        db.update_product(
                            item.db_id,
                            collection_status="cancelled",
                            link_status="cancelled",
                            drive_status="skipped",
                            sheets_status="skipped",
                        )
                logger.info(
                    "Pembuatan link affiliate dibatalkan oleh admin pada tahap Product Review."
                )
                output_fn(
                    "\n[DIBATALKAN] Pembuatan short link affiliate dilewati sesuai pilihan admin."
                )
                output_fn(format_stage3_summary(summary))
                return 0

            summary.review_status = "Approved"
            cards_locator, _ = product_collector.discover_product_cards_locator(offer_page)

            for item in outcome.items:
                link_res = link_collector.collect_link_for_product(
                    page=offer_page,
                    cards_locator=cards_locator,
                    item=item,
                )

                if link_res.success and link_res.short_link:
                    item.affiliate_link = link_res.short_link
                    item.link_status = "verified"
                    if item.db_id is not None:
                        db.update_product(
                            item.db_id,
                            affiliate_link=link_res.short_link,
                            link_status="verified",
                            collection_status="collected",
                        )
                    summary.links_verified += 1
                else:
                    manual_link = prompt_manual_affiliate_link(
                        product_title=item.product_title,
                        reason_message=link_res.message,
                        is_duplicate_link_fn=lambda url, row_id=item.db_id: db.is_affiliate_link_assigned_elsewhere(
                            url, current_row_id=row_id
                        ),
                        input_fn=input_fn,
                        output_fn=output_fn,
                    )
                    if manual_link:
                        item.affiliate_link = manual_link
                        item.link_status = "manual_verified"
                        if item.db_id is not None:
                            db.update_product(
                                item.db_id,
                                affiliate_link=manual_link,
                                link_status="manual_verified",
                                collection_status="collected",
                            )
                        summary.links_verified += 1
                    else:
                        item.link_status = link_res.link_status
                        if item.db_id is not None:
                            db.update_product(
                                item.db_id,
                                affiliate_link="",
                                link_status=link_res.link_status,
                                collection_status="collected",
                            )
                        summary.links_unavailable += 1

    except (LoginRequiredError, SessionExpiredError, VerificationGateError) as exc:
        logger.error(
            "Proses Collector dihentikan karena autentikasi diperlukan, sesi kedaluwarsa, atau verifikasi CAPTCHA/OTP."
        )
        output_fn(f"\n[STATUS: AUTENTIKASI DIPERLUKAN] {exc}")
        output_fn(
            "Silakan perbarui autentikasi manual melalui menu [2] Session Configuration."
        )
        return 2
    except (PlatformRestrictionError, SearchUnavailableError) as exc:
        logger.error(f"Keterbatasan platform/UI terdeteksi: {exc}")
        output_fn(f"\n[KETERBATASAN PLATFORM / UI] {exc}")
        return 1
    except ProductNotFoundError as exc:
        logger.warning(f"Produk tidak ditemukan untuk '{admin_req.keyword}': {exc}")
        summary.review_status = "Empty Search Results"
        output_fn(f"\n[HASIL PENCARIAN KOSONG] {exc}")
        output_fn(format_stage3_summary(summary))
        return 0
    except CollectorError as exc:
        logger.error(f"Product processing failed: {exc}")
        output_fn(f"\n[ERROR] Proses dihentikan: {exc}")
        return 1

    # Stage 4: Sync collected batch to Google Drive & Google Sheets if configured
    drive_links_map: dict[int, str] = {}
    collected_ids = [item.db_id for item in outcome.items if item.db_id is not None]
    persisted_records = db.get_products_by_ids(collected_ids)

    ready_for_google, not_ready_reason = active_google_mgr.is_ready_for_sync()
    if ready_for_google:
        try:
            sync_res = active_google_mgr.sync_products(persisted_records, is_retry=False)
            summary.google_sync = sync_res
            refreshed = db.get_products_by_ids(collected_ids)
            drive_links_map = {
                r.id: r.screenshot_drive_link
                for r in refreshed
                if r.id is not None and r.screenshot_drive_link
            }
        except GoogleIntegrationError as exc:
            safe_err = sanitize_google_error(exc)
            logger.error(f"Sinkronisasi Google mengalami kendala: {safe_err}")
            summary.google_sync_note = f"Pending / Retry Available ({safe_err})"
    else:
        logger.info(
            f"Sinkronisasi otomatis Google dilewati ({not_ready_reason}). "
            "Data tersimpan aman di collector.db dan dapat disinkronkan via menu [4] Google Configuration."
        )
        summary.google_sync_note = (
            "Pending (Atur di menu [4] Google Configuration untuk sinkronisasi)"
        )

    output_fn(
        format_stage3_summary(
            summary,
            items=outcome.items,
            drive_links_by_db_id=drive_links_map,
        )
    )
    return 0


def run_interactive_menu(
    config: AppConfig,
    db: ProductDatabase,
    session_manager: SessionManager,
    logger: logging.Logger,
    google_manager: GoogleIntegrationManager | None = None,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> int:
    """Main interactive CLI loop supporting Collector, Session Management, and Google Integration."""
    current_config = config
    active_google_mgr = google_manager or GoogleIntegrationManager(
        config=current_config,
        db=db,
        logger=logger,
    )

    while True:
        choice = prompt_main_menu(input_fn=input_fn, output_fn=output_fn)

        if choice == "1":
            execute_collector_flow(
                config=current_config,
                db=db,
                session_manager=session_manager,
                logger=logger,
                google_manager=active_google_mgr,
                input_fn=input_fn,
                output_fn=output_fn,
            )
        elif choice == "2":
            handle_session_configuration_menu(
                session_manager=session_manager,
                input_fn=input_fn,
                output_fn=output_fn,
            )
        elif choice == "3":
            handle_session_status_flow(
                session_manager=session_manager,
                input_fn=input_fn,
                output_fn=output_fn,
            )
        elif choice == "4":
            current_config = handle_google_configuration_menu(
                config=current_config,
                google_manager=active_google_mgr,
                input_fn=input_fn,
                output_fn=output_fn,
            )
        elif choice == "5":
            handle_google_integration_status_flow(
                google_manager=active_google_mgr,
                input_fn=input_fn,
                output_fn=output_fn,
            )
        elif choice == "6":
            handle_reset_session_flow(
                session_manager=session_manager,
                input_fn=input_fn,
                output_fn=output_fn,
            )
        elif choice == "7":
            output_fn("\nKeluar dari Shopee Affiliate Product Collector.")
            logger.info("Aplikasi ditutup oleh admin melalui menu Exit.")
            return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_cli_args(argv)

    custom_test_dir = args.test_data_dir.strip() or None
    explicit_test_mode: bool | None = (
        True if (args.test_mode or custom_test_dir is not None) else None
    )

    try:
        config = AppConfig.from_env(
            test_mode=explicit_test_mode,
            test_data_dir=custom_test_dir,
        )
        config.validate()
    except ValueError as exc:
        print(f"[ERROR] Konfigurasi tidak valid: {exc}", file=sys.stderr)
        return 1

    if args.set_test_oauth_config.strip() or args.set_test_oauth_client_id.strip():
        if not config.test_mode:
            print(
                "[ERROR] --set-test-oauth-config dan --set-test-oauth-client-id hanya dapat digunakan saat --test-mode aktif.",
                file=sys.stderr,
            )
            return 1
        try:
            dest_path = provision_test_oauth_config(
                test_root=config.base_dir,
                source_json_path=args.set_test_oauth_config.strip() or None,
                client_id=args.set_test_oauth_client_id.strip(),
                destination_path=config.google_oauth_config_path,
            )
            print(f"[OK] Konfigurasi OAuth testing tersimpan aman di: {dest_path}")
            return 0
        except (ValueError, GoogleIntegrationError, CollectorError) as exc:
            print(f"[ERROR] {sanitize_google_error(exc)}", file=sys.stderr)
            return 1

    if config.test_mode and not args.show_paths:
        print(f"[ISOLATED TEST MODE] Root data testing: {config.base_dir}")

    if args.show_paths:
        resolved_oauth = None
        oauth_error_text = ""
        try:
            resolved_oauth = resolve_oauth_client_config(
                configured_client_id=config.google_oauth_client_id,
                configured_client_secret=config.google_oauth_client_secret,
                credentials_path=config.google_credentials_path,
                bundled_resource_path=config.google_oauth_config_path,
                test_mode=config.test_mode,
                allowed_root_dir=config.base_dir if config.test_mode else None,
            )
        except IsolatedTestPathError as exc:
            print(f"Error isolasi test mode: {exc}")
            return 1
        except Exception as exc:
            oauth_error_text = sanitize_google_error(exc)
            resolved_oauth = None
        if resolved_oauth is not None:
            oauth_status = f"Configured (source={resolved_oauth.source})"
        elif oauth_error_text:
            oauth_status = f"Invalid / Error ({oauth_error_text})"
        else:
            oauth_status = "Not Configured"
        print("\n=============================================")
        print("           RUNTIME PATHS SUMMARY")
        print("=============================================")
        for key, val in config.runtime_paths_summary().items():
            print(f"{key:26s}: {val}")
        print(f"{'google_oauth_status':26s}: {oauth_status}")
        print("=============================================")
        return 0

    logger = setup_logger(
        log_file=config.log_file,
        level=config.log_level,
        test_mode=config.test_mode,
        allowed_root_dir=config.base_dir if config.test_mode else None,
    )

    try:
        db = ProductDatabase(
            config.db_path,
            test_mode=config.test_mode,
            allowed_root_dir=config.base_dir if config.test_mode else None,
        )
        session_manager = SessionManager(config=config, logger=logger)
        google_manager = GoogleIntegrationManager(config=config, db=db, logger=logger)
    except Exception as exc:
        logger.error(f"Gagal menginisialisasi komponen aplikasi: {exc}")
        return 1

    if args.check_config:
        logger.info("Collector configuration check passed")
        logger.info(f"Isolated test mode: {config.test_mode}")
        logger.info(f"Database initialized at: {db.db_path}")
        logger.info(f"Session directory protected at: {config.session_dir}")
        logger.info(
            f"Google credentials directory ready at: {config.google_credentials_path.parent}"
        )
        logger.info(f"Google token path: {config.google_token_path}")
        logger.info(f"Target URL: {config.shopee_affiliate_url}")
        logger.info(f"Headless mode: {config.headless}")
        return 0

    if args.reset_session:
        session_manager.reset_session()
        print("[OK] Session browser lokal berhasil di-reset.")
        return 0

    if args.session_status:
        report = session_manager.get_status(verify_online=False)
        print(format_session_status(report))
        return 0

    if args.google_status:
        g_report = google_manager.get_integration_status(verify_live_connections=False)
        print(format_google_integration_status(g_report))
        return 0

    if args.retry_google_sync:
        try:
            res = google_manager.retry_unsynced_products()
            print(
                f"[OK] Retry selesai — Kandidat: {res.total_candidates}, "
                f"Drive Uploaded: {res.drive_uploaded} (Gagal: {res.drive_failed}), "
                f"Sheets Written: {res.sheets_written} (Duplikat: {res.sheets_duplicates_skipped}, Gagal: {res.sheets_failed})"
            )
            return 0
        except GoogleIntegrationError as exc:
            print(f"[ERROR] {sanitize_google_error(exc)}", file=sys.stderr)
            return 1

    if args.list_products:
        products = db.list_products()
        print("\n=============================================")
        print(f"     DAFTAR PRODUK TERSIMPAN ({len(products)})")
        print("=============================================")
        if not products:
            print("Belum ada produk tersimpan di collector.db.")
        else:
            for p in products:
                print(f"\n[{p.id}] {p.product_title}")
                print(f"    Keyword    : {p.keyword}")
                print(f"    Link       : {p.affiliate_link or '-'}")
                print(f"    Link Status: {p.link_status}")
                print(f"    Screenshot : {p.screenshot_path or '-'}")
                print(f"    Drive Link : {p.screenshot_drive_link or '-'}")
                print(f"    Google Sync: Drive={p.drive_status} | Sheets={p.sheets_status}")
                print(f"    Waktu      : {p.collected_at}")
        print("\n=============================================")
        return 0

    try:
        return run_interactive_menu(
            config=config,
            db=db,
            session_manager=session_manager,
            logger=logger,
            google_manager=google_manager,
        )
    except (KeyboardInterrupt, EOFError):
        print("\n\nInput dihentikan oleh pengguna.")
        logger.warning("Aplikasi dihentikan melalui interupsi terminal.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
