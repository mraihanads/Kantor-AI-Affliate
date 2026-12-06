"""Google OAuth, Auto Drive/Sheets Setup, validation, and sync service for GUI & Desktop."""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Callable

from config import AppConfig
from database.db import ProductDatabase, ProductRecord
from integrations.google_auth import GoogleAuthStatus, sanitize_google_error
from integrations.google_drive import DriveFolderInfo
from integrations.google_manager import (
    GoogleAutoSetupResult,
    GoogleIntegrationManager,
    GoogleIntegrationStatusReport,
    GoogleSyncSummary,
)
from integrations.google_sheets import SpreadsheetInfo
from services.config_service import ConfigService
from utils.exceptions import (
    CollectorTimeoutError,
    GoogleIntegrationError,
    InvalidInputError,
)


def is_timeout_related_error(exc: BaseException) -> bool:
    """Detect whether an exception or its cause represents a network/OAuth timeout."""
    if isinstance(exc, (TimeoutError, CollectorTimeoutError)):
        return True
    cause = getattr(exc, "__cause__", None)
    if isinstance(cause, (TimeoutError, CollectorTimeoutError)):
        return True
    lowered = str(exc or "").lower()
    return any(
        marker in lowered
        for marker in ("timeout", "timed out", "waktu tunggu")
    )


@dataclass(frozen=True)
class GoogleValidationReport:
    """Read-only granular validation result across OAuth, Google Drive, and Google Sheets."""

    overall_status: str
    oauth_status: str
    drive_status: str
    sheets_status: str
    detail_message: str
    validated_at: str
    drive_folder_name: str = ""
    spreadsheet_title: str = ""


@dataclass(frozen=True)
class GoogleConnectAndSetupOutcome:
    """Combined result of OAuth browser login followed by automatic Drive & Spreadsheet setup."""

    auth_status: GoogleAuthStatus
    auto_setup: GoogleAutoSetupResult


class GoogleService:
    """Provides 1-click Google OAuth login, automatic Drive/Spreadsheet setup, and safe sync."""

    def __init__(
        self,
        config_service: ConfigService,
        db: ProductDatabase,
        logger: logging.Logger,
        integration_manager: GoogleIntegrationManager | None = None,
    ) -> None:
        self._config_service = config_service
        self._db = db
        self._logger = logger
        self._manager = integration_manager or GoogleIntegrationManager(
            config=config_service.get_config(),
            db=db,
            logger=logger,
        )
        self._config_service.add_change_listener(self._on_config_updated)

    def _on_config_updated(self, new_config: AppConfig) -> None:
        self._manager.refresh_config(new_config)
        self._manager.drive_client.screenshot_root = new_config.screenshot_dir

    @property
    def manager(self) -> GoogleIntegrationManager:
        return self._manager

    @property
    def config_service(self) -> ConfigService:
        return self._config_service

    @property
    def is_test_mode(self) -> bool:
        return bool(self._config_service.is_test_mode)

    def get_missing_oauth_config_message(self) -> str:
        """Return clear, secret-free guidance when OAuth client config is missing."""
        return self._manager.auth_manager.get_oauth_config_diagnostic_message()

    def has_oauth_client_ready(self) -> bool:
        """True when built-in/configured OAuth Desktop client config is ready for login."""
        return self._manager.auth_manager.has_oauth_client_ready()

    def has_credentials_file(self) -> bool:
        p = self._manager.auth_manager.credentials_path
        return p.exists() and p.is_file()

    def has_token_file(self) -> bool:
        return self._manager.auth_manager.token_store.exists()

    def is_ready_for_sync(self) -> tuple[bool, str]:
        return self._manager.is_ready_for_sync()

    def get_status(self, verify_live_connections: bool = False) -> GoogleIntegrationStatusReport:
        """Return safe Google OAuth, Sheets, and Drive status report."""
        return self._manager.get_integration_status(
            verify_live_connections=verify_live_connections
        )

    # ------------------------------------------------------------------ Legacy file import (preserved for CLI / Stage 4 compat)
    def validate_import_credentials_source(self, source_path: str | Path) -> None:
        self._manager.auth_manager.validate_import_credentials_source(source_path)

    def import_credentials_file(self, source_path: str | Path) -> GoogleAuthStatus:
        self._manager.auth_manager.import_credentials_file(source_path)
        self._manager.record_operational_timestamps(reset_validation=True)
        return self._manager.auth_manager.get_status(attempt_refresh=False)

    # ------------------------------------------------------------------ 1-Click OAuth & Auto Setup
    def connect_account(
        self,
        open_browser: bool = True,
        timeout_seconds: int | None = 180,
    ) -> GoogleAuthStatus:
        """Run unified Google login (Drive/Sheets OAuth + Google Flow Chrome session) in one flow."""
        cfg = self._config_service.get_config()
        auth_status: GoogleAuthStatus | None = None

        if open_browser and not getattr(cfg, "isolated_test_mode", False):
            try:
                from integrations.vino_flow_client import VinoFlowClient

                flow_client = VinoFlowClient(
                    session_root=cfg.session_dir,
                    logger=self._logger,
                    headless=False,
                )
                auth_status, flow_saved = flow_client.run_unified_google_login(
                    lambda opener: self._manager.auth_manager.connect_interactive(
                        open_browser=True,
                        timeout_seconds=timeout_seconds,
                        url_opener=opener,
                    )
                )
                if flow_saved:
                    self._logger.info("Sesi Google Flow berhasil disimpan bersamaan dengan login OAuth.")
            except Exception as exc:
                # Re-raise real OAuth/auth errors; only fall back to system browser if Playwright/Chrome launch failed.
                if isinstance(exc, (GoogleIntegrationError, CollectorTimeoutError, InvalidInputError)):
                    raise
                self._logger.warning(
                    f"Unified Chrome login dilewati ({exc}); fallback ke browser sistem untuk OAuth."
                )
                auth_status = None

        if auth_status is None:
            auth_status = self._manager.auth_manager.connect_interactive(
                open_browser=open_browser,
                timeout_seconds=timeout_seconds,
            )

        if auth_status.authenticated:
            self._manager.record_operational_timestamps(
                validated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            )
        return auth_status

    def run_auto_setup(
        self,
        on_stage: Callable[[str], None] | None = None,
    ) -> GoogleAutoSetupResult:
        """Verify or automatically create Google Drive folder and Google Spreadsheet, saving IDs per user."""
        if on_stage is not None:
            on_stage("Menyiapkan folder Google Drive otomatis...")

        def _persist_drive(folder_id: str, _folder_name: str) -> None:
            self._config_service.set_drive_folder_id(folder_id)
            if on_stage is not None:
                on_stage("Menyiapkan Google Spreadsheet & header kolom otomatis...")

        def _persist_sheets(sheet_id: str, _sheet_title: str) -> None:
            self._config_service.set_spreadsheet_id(sheet_id)

        return self._manager.auto_setup_resources(
            on_drive_ready=_persist_drive,
            on_sheets_ready=_persist_sheets,
        )

    def connect_and_auto_setup(
        self,
        open_browser: bool = True,
        timeout_seconds: int | None = 180,
        on_stage: Callable[[str], None] | None = None,
    ) -> GoogleConnectAndSetupOutcome:
        """Execute OAuth login in browser followed immediately by automatic Drive & Spreadsheet setup."""
        if on_stage is not None:
            on_stage("Menunggu login dan persetujuan akses Google di browser...")

        auth_status = self.connect_account(
            open_browser=open_browser,
            timeout_seconds=timeout_seconds,
        )
        if not auth_status.authenticated:
            return GoogleConnectAndSetupOutcome(
                auth_status=auth_status,
                auto_setup=GoogleAutoSetupResult(
                    drive_ready=False,
                    drive_folder_id="",
                    drive_folder_name="",
                    drive_created=False,
                    sheets_ready=False,
                    spreadsheet_id="",
                    spreadsheet_title="",
                    spreadsheet_created=False,
                    error_message=sanitize_google_error(auth_status.detail_message),
                ),
            )

        setup_res = self.run_auto_setup(on_stage=on_stage)
        return GoogleConnectAndSetupOutcome(
            auth_status=auth_status,
            auto_setup=setup_res,
        )

    def disconnect_account(self, revoke_remote: bool = True) -> GoogleIntegrationStatusReport:
        """Remove local encrypted OAuth token, Drive/Sheets IDs, and Google metadata.

        - Remote revocation is strictly best-effort so offline logout completes cleanly.
        - Never deletes remote Drive folders/Spreadsheets, local SQLite products, pending syncs,
          screenshots, or Shopee session artifacts.
        """
        disc_res = self._manager.auth_manager.disconnect_token_detailed(
            revoke_remote=revoke_remote
        )
        try:
            from integrations.vino_flow_client import VinoFlowClient

            cfg_now = self._config_service.get_config()
            VinoFlowClient(session_root=cfg_now.session_dir, logger=self._logger).clear_session()
        except Exception as exc:  # noqa: BLE001
            self._logger.warning(f"Pembersihan sesi Google Flow dilewati: {exc}")
        updated_cfg = self._config_service.clear_google_resource_ids()
        self._manager.refresh_config(updated_cfg)
        self._manager.clear_google_metadata()

        report = self.get_status(verify_live_connections=False)
        if disc_res.remote_attempted and disc_res.remote_revoked:
            msg = (
                "Akun Google diputuskan dan izin akses di server Google berhasil dicabut. "
                "Data produk, pending sync, screenshot lokal, serta file Drive/Sheets Anda tetap aman."
            )
        elif disc_res.remote_attempted and not disc_res.remote_revoked:
            msg = (
                "Sesi Google lokal dihapus dan konfigurasi Drive/Sheets dibersihkan, "
                "namun pencabutan izin ke server Google tidak dapat diselesaikan karena offline/tidak terjangkau. "
                "Data produk dan screenshot lokal tetap aman."
            )
        else:
            msg = (
                "Sesi Google lokal berhasil dihapus dan konfigurasi Drive/Sheets dibersihkan. "
                "Data produk dan screenshot lokal tetap aman."
            )

        return replace(
            report,
            disconnect_message=msg,
            remote_revoked=disc_res.remote_revoked if disc_res.remote_attempted else None,
        )

    def clear_corrupt_session(self) -> GoogleIntegrationStatusReport:
        """Remove an unreadable or corrupt local Google token without touching local data or settings."""
        self._manager.auth_manager.disconnect_token_detailed(revoke_remote=False)
        self._manager.record_operational_timestamps(reset_validation=True)
        return self.get_status(verify_live_connections=False)

    def validate_connection(self) -> GoogleValidationReport:
        """Perform read-only validation of OAuth, Google Drive API, and Google Sheets API separately."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        auth_stat = self._manager.auth_manager.get_status(attempt_refresh=True)
        self._manager.record_operational_timestamps(validated_at=now_str)

        if not auth_stat.token_present:
            if not auth_stat.credentials_file_valid and auth_stat.credentials_file_present:
                return GoogleValidationReport(
                    overall_status="Validation Failed",
                    oauth_status="Invalid Credentials File",
                    drive_status="Validation Failed",
                    sheets_status="Validation Failed",
                    detail_message=sanitize_google_error(auth_stat.detail_message),
                    validated_at=now_str,
                )
            return GoogleValidationReport(
                overall_status="Not Connected",
                oauth_status="Not Connected",
                drive_status="Not Connected",
                sheets_status="Not Connected",
                detail_message=sanitize_google_error(auth_stat.detail_message),
                validated_at=now_str,
            )

        if auth_stat.expired or not auth_stat.authenticated:
            return GoogleValidationReport(
                overall_status="Authentication Expired",
                oauth_status="Authentication Expired",
                drive_status="Authentication Expired",
                sheets_status="Authentication Expired",
                detail_message=sanitize_google_error(auth_stat.detail_message),
                validated_at=now_str,
            )

        cfg = self._config_service.get_config()
        has_timeout = False
        has_failed = False
        has_unknown = False
        notes: list[str] = ["Google Login: Aktif"]
        resolved_drive_name = ""
        resolved_sheet_title = ""

        if cfg.google_drive_folder_id:
            try:
                d_info = self._manager.drive_client.test_connection(
                    cfg.google_drive_folder_id
                )
                resolved_drive_name = sanitize_google_error(d_info.name)
                drive_status = f"Connected ('{resolved_drive_name}')"
                notes.append(f"Drive: Siap ('{resolved_drive_name}')")
            except Exception as exc:  # noqa: BLE001
                safe_err = sanitize_google_error(exc)
                if is_timeout_related_error(exc):
                    drive_status = "Timeout"
                    has_timeout = True
                elif isinstance(exc, GoogleIntegrationError):
                    drive_status = "Validation Failed"
                    has_failed = True
                else:
                    drive_status = "Unknown Error"
                    has_unknown = True
                notes.append(f"Drive: {safe_err}")
        else:
            drive_status = "Not Configured"
            notes.append("Drive: Belum disiapkan")

        if cfg.google_spreadsheet_id:
            try:
                s_info = self._manager.sheets_client.test_connection(
                    cfg.google_spreadsheet_id
                )
                resolved_sheet_title = sanitize_google_error(s_info.title)
                sheets_status = f"Connected ('{resolved_sheet_title}')"
                notes.append(f"Sheets: Siap ('{resolved_sheet_title}')")
            except Exception as exc:  # noqa: BLE001
                safe_err = sanitize_google_error(exc)
                if is_timeout_related_error(exc):
                    sheets_status = "Timeout"
                    has_timeout = True
                elif isinstance(exc, GoogleIntegrationError):
                    sheets_status = "Validation Failed"
                    has_failed = True
                else:
                    sheets_status = "Unknown Error"
                    has_unknown = True
                notes.append(f"Sheets: {safe_err}")
        else:
            sheets_status = "Not Configured"
            notes.append("Sheets: Belum disiapkan")

        if resolved_drive_name or resolved_sheet_title:
            self._manager.record_operational_timestamps(
                validated_at=now_str,
                drive_folder_name=resolved_drive_name or None,
                spreadsheet_title=resolved_sheet_title or None,
            )

        if has_timeout:
            overall = "Timeout"
        elif has_unknown:
            overall = "Unknown Error"
        elif has_failed:
            overall = "Validation Failed"
        elif not cfg.google_drive_folder_id or not cfg.google_spreadsheet_id:
            overall = "Setup Incomplete"
        else:
            overall = "Connected"

        return GoogleValidationReport(
            overall_status=overall,
            oauth_status="Connected",
            drive_status=drive_status,
            sheets_status=sheets_status,
            detail_message="  •  ".join(notes),
            validated_at=now_str,
            drive_folder_name=resolved_drive_name,
            spreadsheet_title=resolved_sheet_title,
        )

    # ------------------------------------------------------------------ Manual ID helpers (CLI / tests compat)
    def configure_spreadsheet(self, raw_id_or_url: str) -> AppConfig:
        return self._config_service.set_spreadsheet_id(raw_id_or_url)

    def clear_spreadsheet(self) -> AppConfig:
        return self._config_service.clear_spreadsheet_id()

    def configure_drive_folder(self, raw_id_or_url: str) -> AppConfig:
        return self._config_service.set_drive_folder_id(raw_id_or_url)

    def clear_drive_folder(self) -> AppConfig:
        return self._config_service.clear_drive_folder_id()

    def test_sheets_connection(self) -> SpreadsheetInfo:
        sheet_id = self._config_service.get_config().google_spreadsheet_id
        if not sheet_id:
            raise InvalidInputError("Spreadsheet belum disiapkan.")
        return self._manager.sheets_client.test_connection(sheet_id)

    def test_drive_connection(self) -> DriveFolderInfo:
        folder_id = self._config_service.get_config().google_drive_folder_id
        if not folder_id:
            raise InvalidInputError("Drive Folder belum disiapkan.")
        return self._manager.drive_client.test_connection(folder_id)

    def sync_products(
        self,
        records: list[ProductRecord],
        is_retry: bool = False,
    ) -> GoogleSyncSummary:
        return self._manager.sync_products(records, is_retry=is_retry)

    def retry_pending_sync(self, keyword: str | None = None) -> GoogleSyncSummary:
        return self._manager.retry_unsynced_products(keyword=keyword)
