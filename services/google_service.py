"""Google OAuth, Drive, and Sheets service wrapping GoogleIntegrationManager for GUI usage."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from config import AppConfig
from database.db import ProductDatabase, ProductRecord
from integrations.google_auth import GoogleAuthStatus, sanitize_google_error
from integrations.google_drive import DriveFolderInfo
from integrations.google_manager import (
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


class GoogleService:
    """Provides CLI-free Google OAuth, Drive, and Sheets operations without exposing tokens/secrets."""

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
        # Keep drive screenshot_root synchronized if user changed screenshot directory
        self._manager.drive_client.screenshot_root = new_config.screenshot_dir

    @property
    def manager(self) -> GoogleIntegrationManager:
        return self._manager

    @property
    def config_service(self) -> ConfigService:
        return self._config_service

    def has_credentials_file(self) -> bool:
        p = self._manager.auth_manager.credentials_path
        return p.exists() and p.is_file()

    def has_token_file(self) -> bool:
        p = self._manager.auth_manager.token_path
        return p.exists() and p.is_file()

    def is_ready_for_sync(self) -> tuple[bool, str]:
        return self._manager.is_ready_for_sync()

    def get_status(self, verify_live_connections: bool = False) -> GoogleIntegrationStatusReport:
        """Return safe Google OAuth, Sheets, and Drive status report."""
        return self._manager.get_integration_status(
            verify_live_connections=verify_live_connections
        )

    def validate_import_credentials_source(self, source_path: str | Path) -> None:
        """Validate a candidate `google_credentials.json` file without writing or exposing secrets."""
        self._manager.auth_manager.validate_import_credentials_source(source_path)

    def import_credentials_file(self, source_path: str | Path) -> GoogleAuthStatus:
        """Validate and import a local OAuth 2.0 Desktop `google_credentials.json` file."""
        self._manager.auth_manager.import_credentials_file(source_path)
        self._manager.record_operational_timestamps(reset_validation=True)
        return self._manager.auth_manager.get_status(attempt_refresh=False)

    def connect_account(
        self,
        open_browser: bool = True,
        timeout_seconds: int | None = 180,
    ) -> GoogleAuthStatus:
        """Run OAuth 2.0 Desktop consent flow in browser (intended to run in a worker thread)."""
        auth_status = self._manager.auth_manager.connect_interactive(
            open_browser=open_browser,
            timeout_seconds=timeout_seconds,
        )
        if auth_status.authenticated:
            self._manager.record_operational_timestamps(
                validated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            )
        return auth_status

    def disconnect_account(self) -> GoogleIntegrationStatusReport:
        """Safely remove local OAuth session token while preserving credentials, DB, and screenshots."""
        self._manager.auth_manager.disconnect_token()
        self._manager.record_operational_timestamps(reset_validation=True)
        return self.get_status(verify_live_connections=False)

    def validate_connection(self) -> GoogleValidationReport:
        """Perform read-only validation of OAuth, Google Drive API, and Google Sheets API separately."""
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        auth_stat = self._manager.auth_manager.get_status(attempt_refresh=True)
        self._manager.record_operational_timestamps(validated_at=now_str)

        if not auth_stat.credentials_file_present:
            return GoogleValidationReport(
                overall_status="Credentials Missing",
                oauth_status="Credentials Missing",
                drive_status="Credentials Missing",
                sheets_status="Credentials Missing",
                detail_message=sanitize_google_error(auth_stat.detail_message),
                validated_at=now_str,
            )

        if not auth_stat.credentials_file_valid:
            return GoogleValidationReport(
                overall_status="Validation Failed",
                oauth_status="Invalid Credentials File",
                drive_status="Validation Failed",
                sheets_status="Validation Failed",
                detail_message=sanitize_google_error(auth_stat.detail_message),
                validated_at=now_str,
            )

        if not auth_stat.token_present:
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
        notes: list[str] = ["OAuth: Connected"]

        # 1. Separate read-only Google Drive API validation
        if cfg.google_drive_folder_id:
            try:
                d_info = self._manager.drive_client.test_connection(
                    cfg.google_drive_folder_id
                )
                drive_status = f"Connected ('{sanitize_google_error(d_info.name)}')"
                notes.append(f"Drive: OK ('{sanitize_google_error(d_info.name)}')")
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
            notes.append("Drive: Folder ID belum diatur")

        # 2. Separate read-only Google Sheets API validation
        if cfg.google_spreadsheet_id:
            try:
                s_info = self._manager.sheets_client.test_connection(
                    cfg.google_spreadsheet_id
                )
                sheets_status = f"Connected ('{sanitize_google_error(s_info.title)}')"
                notes.append(f"Sheets: OK ('{sanitize_google_error(s_info.title)}')")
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
            notes.append("Sheets: Spreadsheet ID belum diatur")

        if has_timeout:
            overall = "Timeout"
        elif has_unknown:
            overall = "Unknown Error"
        elif has_failed:
            overall = "Validation Failed"
        else:
            overall = "Connected"

        return GoogleValidationReport(
            overall_status=overall,
            oauth_status="Connected",
            drive_status=drive_status,
            sheets_status=sheets_status,
            detail_message="  •  ".join(notes),
            validated_at=now_str,
        )

    def configure_spreadsheet(self, raw_id_or_url: str) -> AppConfig:
        """Validate and persist Google Spreadsheet ID (or full Sheets URL) to user config."""
        return self._config_service.set_spreadsheet_id(raw_id_or_url)

    def clear_spreadsheet(self) -> AppConfig:
        """Clear configured Google Spreadsheet ID from user config."""
        return self._config_service.clear_spreadsheet_id()

    def configure_drive_folder(self, raw_id_or_url: str) -> AppConfig:
        """Validate and persist Google Drive Folder ID (or full Folder URL) to user config."""
        return self._config_service.set_drive_folder_id(raw_id_or_url)

    def clear_drive_folder(self) -> AppConfig:
        """Clear configured Google Drive Folder ID from user config."""
        return self._config_service.clear_drive_folder_id()

    def test_sheets_connection(self) -> SpreadsheetInfo:
        """Verify read-only access to the configured Google Spreadsheet."""
        sheet_id = self._config_service.get_config().google_spreadsheet_id
        if not sheet_id:
            raise InvalidInputError("Spreadsheet ID belum dikonfigurasi.")
        return self._manager.sheets_client.test_connection(sheet_id)

    def test_drive_connection(self) -> DriveFolderInfo:
        """Verify read-only access to the configured Google Drive destination folder."""
        folder_id = self._config_service.get_config().google_drive_folder_id
        if not folder_id:
            raise InvalidInputError("Drive Folder ID belum dikonfigurasi.")
        return self._manager.drive_client.test_connection(folder_id)

    def sync_products(
        self,
        records: list[ProductRecord],
        is_retry: bool = False,
    ) -> GoogleSyncSummary:
        """Upload screenshots to Drive and append product rows to Sheets."""
        return self._manager.sync_products(records, is_retry=is_retry)

    def retry_pending_sync(self, keyword: str | None = None) -> GoogleSyncSummary:
        """Safely retry any unsynced or failed products stored in collector.db."""
        return self._manager.retry_unsynced_products(keyword=keyword)
