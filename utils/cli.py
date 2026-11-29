"""Interactive CLI interface, Session & Google menus, Stage 3 review prompts, and summaries."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from browser.session_manager import SessionManager, SessionStatusReport
from collector.product_normalizer import (
    CollectedProductItem,
    normalize_keyword_input,
    validate_affiliate_short_link,
)
from config import AppConfig, upsert_env_variable
from integrations.google_auth import sanitize_google_error
from integrations.google_manager import (
    GoogleIntegrationManager,
    GoogleIntegrationStatusReport,
    GoogleSyncSummary,
)
from utils.exceptions import (
    CollectorError,
    GoogleIntegrationError,
    InvalidAffiliateLinkError,
    InvalidInputError,
)
from utils.validator import (
    CollectorJobInput,
    KeywordTask,
    extract_or_validate_drive_folder_id,
    extract_or_validate_spreadsheet_id,
    parse_keywords,
    validate_google_drive_folder_url,
    validate_google_sheets_url,
    validate_product_count,
)

BANNER = """=============================================
       SHOPEE AFFILIATE COLLECTOR
============================================="""

MAIN_MENU_TEXT = """
[1] Run Collector
[2] Session Configuration
[3] Session Status
[4] Google Configuration
[5] Google Integration Status
[6] Reset Session
[7] Exit"""

SESSION_CONFIG_MENU_TEXT = """
---------------------------------------------
           SESSION CONFIGURATION
---------------------------------------------
[1] Browser profile session
[2] Import local Playwright storage state
[3] Reset session
[4] Back"""

GOOGLE_CONFIG_MENU_TEXT = """
---------------------------------------------
            GOOGLE CONFIGURATION
---------------------------------------------
[1] Connect Google Account
[2] Configure Spreadsheet ID
[3] Configure Drive Folder ID
[4] Test Google Sheets Connection
[5] Test Google Drive Connection
[6] Retry Pending Google Sync
[7] Back"""


@dataclass
class KeywordRunStats:
    """Execution statistics per keyword for legacy/full-pipeline process summary."""

    keyword: str
    target: int
    processed: int = 0
    successful: int = 0
    failed: int = 0
    duplicates: int = 0


@dataclass(frozen=True)
class Stage3CollectorInput:
    """Validated Stage 3 admin collector input."""

    keyword: str
    target_count: int


@dataclass
class Stage3CollectorSummary:
    """Detailed Stage 3-4 Product Collector & Google sync execution summary."""

    keyword: str
    target: int
    inspected: int = 0
    collected: int = 0
    screenshots_saved: int = 0
    links_verified: int = 0
    links_unavailable: int = 0
    duplicates_skipped: int = 0
    failed: int = 0
    review_status: str = "Completed"
    google_sync: GoogleSyncSummary | None = None
    google_sync_note: str = ""


def _prompt_until_valid(
    prompt_label: str,
    validator_fn: Callable[[str], object],
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> object:
    """Continuously prompt user until validator_fn succeeds without InvalidInputError."""
    while True:
        output_fn(f"\n{prompt_label}")
        raw_value = input_fn("> ")
        try:
            return validator_fn(raw_value)
        except InvalidInputError as exc:
            output_fn(f"[VALIDASI GAGAL] {exc}")


def _validate_choice(raw_value: str, valid_choices: set[str]) -> str:
    cleaned = raw_value.strip()
    if cleaned not in valid_choices:
        sorted_opts = ", ".join(sorted(valid_choices))
        raise InvalidInputError(f"Pilihan tidak valid. Pilih salah satu dari: {sorted_opts}.")
    return cleaned


def _parse_yes_no(raw_value: str) -> bool:
    normalized = raw_value.strip().lower()
    if normalized in {"y", "yes", "ya"}:
        return True
    if normalized in {"n", "no", "tidak"}:
        return False
    raise InvalidInputError("Masukkan 'Y' (Ya) atau 'N' (Tidak).")


def prompt_main_menu(
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> str:
    """Display main CLI menu and return chosen option ('1'..'7')."""
    output_fn(f"\n{BANNER}")
    output_fn(MAIN_MENU_TEXT)
    return _prompt_until_valid(  # type: ignore[return-value]
        "Pilih menu (1-7):",
        lambda val: _validate_choice(val, {"1", "2", "3", "4", "5", "6", "7"}),
        input_fn=input_fn,
        output_fn=output_fn,
    )


def collect_stage3_collector_input(
    max_products_per_keyword: int = 500,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> Stage3CollectorInput | None:
    """Prompt admin for Stage 3 product keyword, target count, and [1] Mulai / [2] Batal."""
    keyword: str = _prompt_until_valid(  # type: ignore[assignment]
        "Keyword produk:",
        normalize_keyword_input,
        input_fn=input_fn,
        output_fn=output_fn,
    )

    target_count: int = _prompt_until_valid(  # type: ignore[assignment]
        "Target jumlah produk:",
        lambda val: validate_product_count(val, max_limit=max_products_per_keyword),
        input_fn=input_fn,
        output_fn=output_fn,
    )

    config_block = "\n".join(
        [
            "",
            "========================================",
            "COLLECTOR CONFIGURATION",
            "========================================",
            "",
            f"Keyword: {keyword}",
            f"Target: {target_count} produk",
            "",
            "[1] Mulai",
            "[2] Batal",
        ]
    )
    output_fn(config_block)

    action_choice: str = _prompt_until_valid(  # type: ignore[assignment]
        "Pilih aksi (1-2):",
        lambda val: _validate_choice(val, {"1", "2"}),
        input_fn=input_fn,
        output_fn=output_fn,
    )
    if action_choice == "2":
        output_fn("\nProses Collector dibatalkan oleh admin.")
        return None

    return Stage3CollectorInput(keyword=keyword, target_count=target_count)


def format_product_review(items: list[CollectedProductItem]) -> str:
    """Format the Stage 3 Product Review list before affiliate link processing."""
    lines = [
        "",
        "========================================",
        "PRODUCT REVIEW",
        "========================================",
        "",
    ]

    for idx, item in enumerate(items, start=1):
        lines.extend(
            [
                f"{idx}. {item.product_title}",
                f"   Screenshot: {item.screenshot_status}",
                f"   Link: {item.link_status}",
                "",
            ]
        )

    lines.extend(
        [
            "========================================",
            "",
            f"Collected: {len(items)}",
        ]
    )
    return "\n".join(lines)


def prompt_product_review(
    items: list[CollectedProductItem],
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> bool:
    """Display collected products for review and return True if admin approves link processing."""
    output_fn(format_product_review(items))
    return _prompt_until_valid(  # type: ignore[return-value]
        "Proceed? (Y/N)",
        _parse_yes_no,
        input_fn=input_fn,
        output_fn=output_fn,
    )


def prompt_manual_affiliate_link(
    product_title: str,
    reason_message: str,
    is_duplicate_link_fn: Callable[[str], bool] | None = None,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> str | None:
    """Offer optional manual affiliate short link entry when automated UI retrieval is unavailable."""
    output_fn(f"\n[LINK OTOMATIS TIDAK TERSEDIA] {product_title}")
    output_fn(f"Alasan: {reason_message}")

    while True:
        output_fn(
            "Masukkan short link affiliate manual (atau tekan [ENTER] untuk simpan tanpa link):"
        )
        raw_link = input_fn("> ").strip()
        if not raw_link:
            return None

        try:
            valid_link = validate_affiliate_short_link(raw_link)
        except InvalidAffiliateLinkError as exc:
            output_fn(f"[LINK TIDAK VALID] {exc}")
            continue

        if is_duplicate_link_fn is not None and is_duplicate_link_fn(valid_link):
            output_fn(
                "[LINK DITOLAK] Short link tersebut sudah terasosiasi dengan produk lain di database."
            )
            continue

        confirmed: bool = _prompt_until_valid(  # type: ignore[assignment]
            f"Konfirmasi simpan short link ini untuk '{product_title}'? (Y/N):",
            _parse_yes_no,
            input_fn=input_fn,
            output_fn=output_fn,
        )
        if confirmed:
            return valid_link
        return None


def format_stage3_summary(
    summary: Stage3CollectorSummary,
    items: list[CollectedProductItem] | None = None,
    drive_links_by_db_id: dict[int, str] | None = None,
) -> str:
    """Format Stage 3-4 Collector & Google Sync summary block."""
    lines = [
        "",
        "=============================================",
        "             COLLECTOR SUMMARY",
        "=============================================",
        "",
    ]

    if items:
        lines.append("Hasil Produk & Link Affiliate:")
        for idx, item in enumerate(items, start=1):
            link_display = (
                item.affiliate_link if item.affiliate_link else f"({item.link_status})"
            )
            shot_display = (
                item.screenshot_path if item.screenshot_path else f"({item.screenshot_status})"
            )
            item_lines = [
                f"  {idx}. {item.product_title}",
                f"     Link       : {link_display}",
                f"     Screenshot : {shot_display}",
            ]
            if drive_links_by_db_id and item.db_id and drive_links_by_db_id.get(item.db_id):
                item_lines.append(
                    f"     Drive URL  : {drive_links_by_db_id[item.db_id]}"
                )
            lines.extend(item_lines)
        lines.append("")

    lines.extend(
        [
            f"Keyword              : {summary.keyword}",
            f"Target               : {summary.target}",
            f"Inspected Cards      : {summary.inspected}",
            f"Collected Products   : {summary.collected}",
            f"Screenshots Saved    : {summary.screenshots_saved}",
            f"Affiliate Links OK   : {summary.links_verified}",
            f"Links Unavailable    : {summary.links_unavailable}",
            f"Duplicates Skipped   : {summary.duplicates_skipped}",
            f"Failed Items         : {summary.failed}",
            f"Review Status        : {summary.review_status}",
        ]
    )

    if summary.google_sync is not None:
        gs = summary.google_sync
        lines.extend(
            [
                "---------------------------------------------",
                f"Drive Uploaded       : {gs.drive_uploaded}",
                f"Drive Failed         : {gs.drive_failed}",
                f"Sheets Rows Written  : {gs.sheets_written}",
                f"Sheets Duplicates    : {gs.sheets_duplicates_skipped}",
                f"Sheets Failed        : {gs.sheets_failed}",
            ]
        )
    elif summary.google_sync_note:
        lines.extend(
            [
                "---------------------------------------------",
                f"Google Sync          : {summary.google_sync_note}",
            ]
        )

    lines.extend(
        [
            "",
            "Process completed.",
        ]
    )
    return "\n".join(lines)


def format_session_status(report: SessionStatusReport) -> str:
    """Format safe session status report (never outputs cookie/token/state values)."""
    mode_label = (
        "Browser Profile Session"
        if report.active_mode == "profile"
        else "Local Playwright Storage State"
    )
    return "\n".join(
        [
            "",
            "=============================================",
            "               SESSION STATUS",
            "=============================================",
            f"Active Mode          : {mode_label} ({report.active_mode})",
            f"Browser Profile      : {'Available' if report.profile_exists else 'Not Found'}",
            f"Local Storage State  : {'Available' if report.storage_state_exists else 'Not Found'}",
            f"File Permissions     : {'Protected' if report.permissions_secured else 'Standard'}",
            f"Headless Mode        : {'Enabled' if report.headless_configured else 'Disabled'}",
            f"Target Offer URL     : {report.target_url}",
            f"Auth Status          : {report.auth_status}",
            f"Last Updated         : {report.last_updated_at}",
            f"Last Verified        : {report.last_verified_at}",
            f"Info                 : {report.detail_message}",
            "=============================================",
        ]
    )


def format_google_integration_status(report: GoogleIntegrationStatusReport) -> str:
    """Format safe Google Integration Status (never displays credentials or OAuth tokens)."""
    auth = report.auth_status
    return "\n".join(
        [
            "",
            "=============================================",
            "         GOOGLE INTEGRATION STATUS",
            "=============================================",
            f"OAuth Credentials    : {'Available' if auth.credentials_file_valid else auth.status_label}",
            f"OAuth Token          : {'Saved Locally' if auth.token_present else 'Not Found'}",
            f"Account Auth Status  : {auth.status_label}",
            f"File Permissions     : {'Protected' if auth.permissions_protected else 'Standard'}",
            f"Spreadsheet ID       : {report.spreadsheet_display}",
            f"Google Sheets Status : {report.sheets_connection_status}",
            f"Drive Folder ID      : {report.drive_folder_display}",
            f"Google Drive Status  : {report.drive_connection_status}",
            f"Pending Local Sync   : {report.pending_sync_count} produk",
            f"Info                 : {auth.detail_message}",
            "=============================================",
        ]
    )


def handle_google_integration_status_flow(
    google_manager: GoogleIntegrationManager,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> None:
    """Display local Google Integration Status and optionally run live API connection tests."""
    local_report = google_manager.get_integration_status(verify_live_connections=False)
    output_fn(format_google_integration_status(local_report))

    if (
        local_report.auth_status.token_present
        and (local_report.spreadsheet_configured or local_report.drive_folder_configured)
    ):
        test_now: bool = _prompt_until_valid(  # type: ignore[assignment]
            "Uji koneksi langsung ke Google Sheets & Drive API sekarang? (Y/N):",
            _parse_yes_no,
            input_fn=input_fn,
            output_fn=output_fn,
        )
        if test_now:
            live_report = google_manager.get_integration_status(
                verify_live_connections=True
            )
            output_fn(format_google_integration_status(live_report))


def handle_google_configuration_menu(
    config: AppConfig,
    google_manager: GoogleIntegrationManager,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> AppConfig:
    """Interactive submenu for Google OAuth, Spreadsheet/Drive IDs, API tests, and sync retry."""
    current_config = config

    while True:
        output_fn(GOOGLE_CONFIG_MENU_TEXT)
        choice: str = _prompt_until_valid(  # type: ignore[assignment]
            "Pilih konfigurasi Google (1-7):",
            lambda val: _validate_choice(val, {"1", "2", "3", "4", "5", "6", "7"}),
            input_fn=input_fn,
            output_fn=output_fn,
        )

        if choice == "7":
            return current_config

        if choice == "1":
            try:
                status = google_manager.auth_manager.connect_interactive(open_browser=True)
                output_fn(f"\n[OK] Status Akun Google: {status.status_label} — {status.detail_message}")
                if status.authenticated and (
                    not current_config.google_drive_folder_id
                    or not current_config.google_spreadsheet_id
                ):
                    setup_res = google_manager.auto_setup_resources()
                    if setup_res.drive_ready and setup_res.drive_folder_id:
                        upsert_env_variable(
                            current_config.env_file_path,
                            "GOOGLE_DRIVE_FOLDER_ID",
                            setup_res.drive_folder_id,
                            update_os_environ=not current_config.test_mode,
                        )
                    if setup_res.sheets_ready and setup_res.spreadsheet_id:
                        upsert_env_variable(
                            current_config.env_file_path,
                            "GOOGLE_SPREADSHEET_ID",
                            setup_res.spreadsheet_id,
                            update_os_environ=not current_config.test_mode,
                        )
                    current_config = AppConfig.from_env(
                        base_dir=current_config.base_dir,
                        test_mode=current_config.test_mode,
                        test_data_dir=current_config.base_dir if current_config.test_mode else None,
                    )
                    google_manager.refresh_config(current_config)
                    if setup_res.success:
                        output_fn(
                            f"[AUTO SETUP OK] Folder Drive: '{setup_res.drive_folder_name}' | "
                            f"Spreadsheet: '{setup_res.spreadsheet_title}'"
                        )
                    elif setup_res.error_message:
                        output_fn(f"[AUTO SETUP PERLU DILANJUTKAN] {setup_res.error_message}")
            except GoogleIntegrationError as exc:
                output_fn(f"\n[GAGAL AUTENTIKASI GOOGLE] {sanitize_google_error(exc)}")

        elif choice == "2":
            output_fn(
                "\nMasukkan Google Spreadsheet ID atau URL lengkap Google Sheets:"
            )
            raw_sheet = input_fn("> ")
            try:
                clean_sheet_id = extract_or_validate_spreadsheet_id(raw_sheet)
                upsert_env_variable(
                    current_config.env_file_path,
                    "GOOGLE_SPREADSHEET_ID",
                    clean_sheet_id,
                    update_os_environ=not current_config.test_mode,
                )
                current_config = AppConfig.from_env(
                    base_dir=current_config.base_dir,
                    test_mode=current_config.test_mode,
                    test_data_dir=current_config.base_dir if current_config.test_mode else None,
                )
                google_manager.refresh_config(current_config)
                output_fn("\n[OK] GOOGLE_SPREADSHEET_ID berhasil disimpan ke .env.")
            except (InvalidInputError, ValueError) as exc:
                output_fn(f"\n[VALIDASI GAGAL] {exc}")

        elif choice == "3":
            output_fn(
                "\nMasukkan Google Drive Folder ID atau URL lengkap folder Google Drive:"
            )
            raw_folder = input_fn("> ")
            try:
                clean_folder_id = extract_or_validate_drive_folder_id(raw_folder)
                upsert_env_variable(
                    current_config.env_file_path,
                    "GOOGLE_DRIVE_FOLDER_ID",
                    clean_folder_id,
                    update_os_environ=not current_config.test_mode,
                )
                current_config = AppConfig.from_env(
                    base_dir=current_config.base_dir,
                    test_mode=current_config.test_mode,
                    test_data_dir=current_config.base_dir if current_config.test_mode else None,
                )
                google_manager.refresh_config(current_config)
                output_fn("\n[OK] GOOGLE_DRIVE_FOLDER_ID berhasil disimpan ke .env.")
            except (InvalidInputError, ValueError) as exc:
                output_fn(f"\n[VALIDASI GAGAL] {exc}")

        elif choice == "4":
            if not current_config.google_spreadsheet_id:
                output_fn(
                    "\n[BELUM DIKONFIGURASI] Silakan atur Spreadsheet ID terlebih dahulu pada opsi [2]."
                )
                continue
            try:
                info = google_manager.sheets_client.test_connection(
                    current_config.google_spreadsheet_id
                )
                output_fn(
                    f"\n[OK] Terhubung ke Google Sheets: '{info.title}' (Tab utama: '{info.primary_sheet_name}')"
                )
            except GoogleIntegrationError as exc:
                output_fn(f"\n[KONEKSI SHEETS GAGAL] {sanitize_google_error(exc)}")

        elif choice == "5":
            if not current_config.google_drive_folder_id:
                output_fn(
                    "\n[BELUM DIKONFIGURASI] Silakan atur Drive Folder ID terlebih dahulu pada opsi [3]."
                )
                continue
            try:
                folder_info = google_manager.drive_client.test_connection(
                    current_config.google_drive_folder_id
                )
                output_fn(
                    f"\n[OK] Terhubung ke Folder Google Drive: '{folder_info.name}'"
                )
            except GoogleIntegrationError as exc:
                output_fn(f"\n[KONEKSI DRIVE GAGAL] {sanitize_google_error(exc)}")

        elif choice == "6":
            try:
                retry_res = google_manager.retry_unsynced_products()
                if retry_res.total_candidates == 0:
                    output_fn(
                        "\n[INFO] Seluruh produk di database lokal sudah tersinkronisasi."
                    )
                else:
                    output_fn(
                        "\n[RETRY SELESAI] "
                        f"Kandidat: {retry_res.total_candidates} | "
                        f"Drive Uploaded: {retry_res.drive_uploaded} (Gagal: {retry_res.drive_failed}) | "
                        f"Sheets Written: {retry_res.sheets_written} "
                        f"(Duplikat: {retry_res.sheets_duplicates_skipped}, Gagal: {retry_res.sheets_failed})"
                    )
            except GoogleIntegrationError as exc:
                output_fn(f"\n[RETRY GAGAL] {sanitize_google_error(exc)}")


def handle_reset_session_flow(
    session_manager: SessionManager,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> bool:
    """Ask confirmation and reset local session artifacts if confirmed."""
    confirmed: bool = _prompt_until_valid(  # type: ignore[assignment]
        "Yakin ingin me-reset seluruh session browser lokal? (Y/N):",
        _parse_yes_no,
        input_fn=input_fn,
        output_fn=output_fn,
    )
    if not confirmed:
        output_fn("\nReset session dibatalkan.")
        return False

    session_manager.reset_session()
    output_fn("\n[OK] Session browser lokal berhasil dihapus dan di-reset.")
    return True


def handle_session_status_flow(
    session_manager: SessionManager,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> None:
    """Display local session status and optionally verify live authentication."""
    local_report = session_manager.get_status(verify_online=False)
    output_fn(format_session_status(local_report))

    if session_manager.has_usable_local_session():
        check_live: bool = _prompt_until_valid(  # type: ignore[assignment]
            "Verifikasi autentikasi langsung ke Shopee Affiliate sekarang? (Y/N):",
            _parse_yes_no,
            input_fn=input_fn,
            output_fn=output_fn,
        )
        if check_live:
            try:
                live_report = session_manager.get_status(verify_online=True)
                output_fn(format_session_status(live_report))
            except CollectorError as exc:
                output_fn(f"\n[ERROR] Gagal memverifikasi sesi: {exc}")


def handle_session_configuration_menu(
    session_manager: SessionManager,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> None:
    """Interactive submenu for configuring Browser Profile, importing Storage State, or Reset."""
    while True:
        output_fn(SESSION_CONFIG_MENU_TEXT)
        choice: str = _prompt_until_valid(  # type: ignore[assignment]
            "Pilih konfigurasi session (1-4):",
            lambda val: _validate_choice(val, {"1", "2", "3", "4"}),
            input_fn=input_fn,
            output_fn=output_fn,
        )

        if choice == "4":
            return

        if choice == "1":
            if session_manager.has_profile_session():
                open_browser: bool = _prompt_until_valid(  # type: ignore[assignment]
                    "Profil browser lokal sudah ada. Buka browser untuk login ulang / perbarui sesi? (Y/N):",
                    _parse_yes_no,
                    input_fn=input_fn,
                    output_fn=output_fn,
                )
                if not open_browser:
                    session_manager.set_active_mode("profile")
                    output_fn("\n[OK] Mode session diatur menggunakan Browser Profile lokal.")
                    continue

            try:
                result = session_manager.configure_browser_profile_session(
                    input_fn=input_fn,
                    output_fn=output_fn,
                )
                output_fn(f"\n[STATUS AUTENTIKASI] {result.status_label}: {result.message}")
            except CollectorError as exc:
                output_fn(f"\n[ERROR] {exc}")

        elif choice == "2":
            output_fn(
                "\nMasukkan path file Playwright storage state lokal (.json):"
            )
            raw_path = input_fn("> ")
            try:
                session_manager.import_storage_state(raw_path)
                output_fn(
                    "\n[OK] Storage state lokal berhasil disimpan secara aman dan diaktifkan."
                )
            except CollectorError as exc:
                output_fn(f"\n[GAGAL IMPOR] {exc}")

        elif choice == "3":
            handle_reset_session_flow(
                session_manager=session_manager,
                input_fn=input_fn,
                output_fn=output_fn,
            )


def collect_admin_input(
    max_products_per_keyword: int = 500,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
    show_banner: bool = True,
) -> CollectorJobInput | None:
    """Legacy Stage 1 full-pipeline input collector (preserved for compatibility)."""
    if show_banner:
        output_fn(BANNER)

    keywords: list[str] = _prompt_until_valid(  # type: ignore[assignment]
        "Masukkan kata kunci produk (pisahkan dengan koma jika lebih dari satu):",
        parse_keywords,
        input_fn=input_fn,
        output_fn=output_fn,
    )

    tasks: list[KeywordTask] = []
    if len(keywords) == 1:
        count: int = _prompt_until_valid(  # type: ignore[assignment]
            "Jumlah produk:",
            lambda val: validate_product_count(val, max_limit=max_products_per_keyword),
            input_fn=input_fn,
            output_fn=output_fn,
        )
        tasks.append(KeywordTask(keyword=keywords[0], target_count=count))
    else:
        output_fn(f"\nTerdeteksi {len(keywords)} kata kunci: {', '.join(keywords)}")
        same_count_mode: bool = _prompt_until_valid(  # type: ignore[assignment]
            "Gunakan jumlah produk yang sama untuk semua kata kunci? (Y/N):",
            _parse_yes_no,
            input_fn=input_fn,
            output_fn=output_fn,
        )
        if same_count_mode:
            shared_count: int = _prompt_until_valid(  # type: ignore[assignment]
                "Jumlah produk (untuk setiap kata kunci):",
                lambda val: validate_product_count(val, max_limit=max_products_per_keyword),
                input_fn=input_fn,
                output_fn=output_fn,
            )
            for kw in keywords:
                tasks.append(KeywordTask(keyword=kw, target_count=shared_count))
        else:
            for kw in keywords:
                kw_count: int = _prompt_until_valid(  # type: ignore[assignment]
                    f"Jumlah produk untuk '{kw}':",
                    lambda val: validate_product_count(val, max_limit=max_products_per_keyword),
                    input_fn=input_fn,
                    output_fn=output_fn,
                )
                tasks.append(KeywordTask(keyword=kw, target_count=kw_count))

    sheets_url: str = _prompt_until_valid(  # type: ignore[assignment]
        "Google Sheets URL:",
        validate_google_sheets_url,
        input_fn=input_fn,
        output_fn=output_fn,
    )

    drive_folder_url: str = _prompt_until_valid(  # type: ignore[assignment]
        "Google Drive Folder URL:",
        validate_google_drive_folder_url,
        input_fn=input_fn,
        output_fn=output_fn,
    )

    output_fn("\n---------------------------------------------")
    output_fn("Ringkasan Tugas Tervalidasi:")
    for idx, task in enumerate(tasks, start=1):
        output_fn(f"  {idx}. {task.keyword} ({task.target_count} produk)")
    output_fn(f"  Sheets URL : {sheets_url}")
    output_fn(f"  Drive URL  : {drive_folder_url}")
    output_fn("---------------------------------------------")

    confirmed: bool = _prompt_until_valid(  # type: ignore[assignment]
        "Mulai proses? (Y/N):",
        _parse_yes_no,
        input_fn=input_fn,
        output_fn=output_fn,
    )
    if not confirmed:
        output_fn("\nProses dibatalkan oleh admin.")
        return None

    return CollectorJobInput(
        tasks=tasks,
        sheets_url=sheets_url,
        drive_folder_url=drive_folder_url,
    )


def format_process_summary(
    stats_list: list[KeywordRunStats],
    sheets_status: str = "Not Connected",
    drive_status: str = "Not Connected",
) -> str:
    """Format legacy/full-pipeline process summary block."""
    lines = [
        "",
        "=============================================",
        "             PROCESS SUMMARY",
        "=============================================",
        "",
    ]

    for idx, stats in enumerate(stats_list):
        if idx > 0:
            lines.append("---------------------------------------------")
        lines.extend(
            [
                f"Keyword              : {stats.keyword}",
                f"Target               : {stats.target}",
                f"Processed            : {stats.processed}",
                f"Successful           : {stats.successful}",
                f"Failed               : {stats.failed}",
                f"Duplicates           : {stats.duplicates}",
            ]
        )

    lines.extend(
        [
            "",
            f"Google Sheets        : {sheets_status}",
            f"Google Drive         : {drive_status}",
            "",
            "Process completed.",
        ]
    )
    return "\n".join(lines)
