"""High-level coordinator for Google OAuth, Auto Drive/Sheets Setup, sync, and retries."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from browser.session_manager import apply_secure_permissions
from config import AppConfig
from database.db import ProductDatabase, ProductRecord
from integrations.google_auth import GoogleAuthManager, GoogleAuthStatus, sanitize_google_error
from integrations.google_drive import DEFAULT_DRIVE_FOLDER_NAME, GoogleDriveClient
from integrations.google_sheets import (
    DEFAULT_SPREADSHEET_TITLE,
    GoogleSheetsClient,
    SheetProductRow,
)
from utils.exceptions import GoogleIntegrationError
from utils.paths import is_reparse_point_or_symlink, validate_runtime_path_safety


def _mask_resource_id(raw_id: str) -> str:
    cleaned = (raw_id or "").strip()
    if not cleaned:
        return "Not Configured"
    if len(cleaned) <= 10:
        return "Configured"
    return f"Configured ({cleaned[:4]}...{cleaned[-4:]})"


@dataclass(frozen=True)
class GoogleAutoSetupResult:
    """Outcome of automatic Google Drive folder and Google Spreadsheet provisioning."""

    drive_ready: bool
    drive_folder_id: str
    drive_folder_name: str
    drive_created: bool
    sheets_ready: bool
    spreadsheet_id: str
    spreadsheet_title: str
    spreadsheet_created: bool
    error_message: str = ""

    @property
    def success(self) -> bool:
        return self.drive_ready and self.sheets_ready and not self.error_message


@dataclass(frozen=True)
class GoogleIntegrationStatusReport:
    """Safe, credential-free status report for GUI and CLI."""

    auth_status: GoogleAuthStatus
    spreadsheet_configured: bool
    spreadsheet_display: str
    sheets_connection_status: str
    drive_folder_configured: bool
    drive_folder_display: str
    drive_connection_status: str
    pending_sync_count: int
    last_validated_at: str = "-"
    last_sync_at: str = "-"
    drive_folder_name: str = ""
    spreadsheet_title: str = ""
    disconnect_message: str = ""
    remote_revoked: bool | None = None


@dataclass
class GoogleSyncSummary:
    """Aggregated outcome of syncing collected products to Google Drive and Google Sheets."""

    total_candidates: int = 0
    drive_uploaded: int = 0
    drive_failed: int = 0
    drive_skipped: int = 0
    sheets_written: int = 0
    sheets_duplicates_skipped: int = 0
    sheets_failed: int = 0


class GoogleIntegrationManager:
    """Orchestrates Google OAuth, automatic Drive & Sheets setup, uploads, appends, and retries."""

    def __init__(
        self,
        config: AppConfig,
        db: ProductDatabase,
        logger: logging.Logger,
        auth_manager: GoogleAuthManager | None = None,
        drive_client: GoogleDriveClient | None = None,
        sheets_client: GoogleSheetsClient | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.logger = logger
        test_mode = bool(getattr(config, "test_mode", False))
        allowed_root = config.base_dir if test_mode else None
        self.auth_manager = auth_manager or GoogleAuthManager(
            credentials_path=config.google_credentials_path,
            token_path=config.google_token_path,
            logger=logger,
            oauth_client_id=getattr(config, "google_oauth_client_id", ""),
            oauth_client_secret=getattr(config, "google_oauth_client_secret", ""),
            bundled_oauth_path=getattr(config, "google_oauth_config_path", None),
            test_mode=test_mode,
            allowed_root_dir=allowed_root,
        )
        self.drive_client = drive_client or GoogleDriveClient(
            auth_manager=self.auth_manager,
            screenshot_root=config.screenshot_dir,
            session_dir=config.session_dir,
            credentials_dir=config.google_credentials_path.parent,
            logger=logger,
        )
        self.sheets_client = sheets_client or GoogleSheetsClient(
            auth_manager=self.auth_manager,
            logger=logger,
        )
        self.meta_path = validate_runtime_path_safety(
            config.google_credentials_path.parent / "google_meta.json",
            test_mode=test_mode,
            allowed_root_dir=allowed_root,
            context="google_meta_path",
        )

    def _read_meta(self) -> dict[str, str]:
        if not self.meta_path.exists():
            return {}
        try:
            data = json.loads(self.meta_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
        except (OSError, json.JSONDecodeError):
            pass
        return {}

    def _delete_meta_file(self) -> None:
        """Remove local `google_meta.json` cleanly when no metadata remains."""
        if is_reparse_point_or_symlink(self.meta_path):
            return
        try:
            self.meta_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _write_meta(self, meta: dict[str, str]) -> None:
        if not meta:
            self._delete_meta_file()
            return
        try:
            self.meta_path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(meta, indent=2).encode("utf-8")
            fd, tmp_name = tempfile.mkstemp(
                dir=str(self.meta_path.parent),
                prefix=".tmp_gmeta_",
            )
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(payload)
                apply_secure_permissions(tmp_path)
                os.replace(tmp_path, self.meta_path)
                apply_secure_permissions(self.meta_path)
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise
        except OSError:
            pass

    def record_operational_timestamps(
        self,
        *,
        validated_at: str | None = None,
        synced_at: str | None = None,
        drive_folder_name: str | None = None,
        spreadsheet_title: str | None = None,
        reset_validation: bool = False,
        reset_sync: bool = False,
        clear_resource_names: bool = False,
    ) -> None:
        """Persist non-sensitive operational timestamps and resource display names."""
        meta = self._read_meta()
        if reset_validation:
            meta.pop("last_validated_at", None)
        if reset_sync:
            meta.pop("last_sync_at", None)
        if clear_resource_names:
            meta.pop("drive_folder_name", None)
            meta.pop("spreadsheet_title", None)
        if validated_at is not None:
            meta["last_validated_at"] = validated_at
        if synced_at is not None:
            meta["last_sync_at"] = synced_at
        if drive_folder_name is not None:
            meta["drive_folder_name"] = drive_folder_name
        if spreadsheet_title is not None:
            meta["spreadsheet_title"] = spreadsheet_title
        self._write_meta(meta)

    def clear_google_metadata(self) -> None:
        """Clear Google account-linked metadata (`google_meta.json`) without touching local DB or Shopee data."""
        self._delete_meta_file()

    def _resolve_last_sync_display(self, meta: dict[str, str]) -> str:
        stored = (meta.get("last_sync_at") or "").strip()
        if stored:
            return stored
        all_rows = self.db.list_products()
        synced_times = [
            r.collected_at
            for r in all_rows
            if r.collected_at
            and (
                r.sheets_status in ("synced", "duplicate_skipped")
                or r.drive_status == "uploaded"
            )
        ]
        return synced_times[-1] if synced_times else "-"

    def refresh_config(self, new_config: AppConfig) -> None:
        """Update in-memory configuration when IDs or OAuth client settings change."""
        self.config = new_config
        new_test_mode = bool(getattr(new_config, "test_mode", False))
        new_allowed_root = new_config.base_dir if new_test_mode else None
        self.meta_path = validate_runtime_path_safety(
            new_config.google_credentials_path.parent / "google_meta.json",
            test_mode=new_test_mode,
            allowed_root_dir=new_allowed_root,
            context="google_meta_path",
        )
        self.auth_manager.update_oauth_client_settings(
            oauth_client_id=getattr(new_config, "google_oauth_client_id", ""),
            oauth_client_secret=getattr(new_config, "google_oauth_client_secret", ""),
            bundled_oauth_path=getattr(new_config, "google_oauth_config_path", None),
            credentials_path=new_config.google_credentials_path,
            token_path=new_config.google_token_path,
            test_mode=new_test_mode,
            allowed_root_dir=new_allowed_root,
        )
        self.drive_client.screenshot_root = Path(new_config.screenshot_dir).resolve()
        self.drive_client.session_dir = Path(new_config.session_dir).resolve()
        self.drive_client.credentials_dir = Path(new_config.google_credentials_path).resolve().parent

    def auto_setup_resources(
        self,
        *,
        on_drive_ready: Callable[[str, str], None] | None = None,
        on_sheets_ready: Callable[[str, str], None] | None = None,
        folder_name: str = DEFAULT_DRIVE_FOLDER_NAME,
        spreadsheet_title: str = DEFAULT_SPREADSHEET_TITLE,
    ) -> GoogleAutoSetupResult:
        """Automatically verify or create the Google Drive folder and Google Spreadsheet.

        - Step 1: Ensure Google Drive folder (`Shopee Product Collector`) exists without duplicates.
        - Step 2: Ensure Google Spreadsheet (`Shopee Affiliate Product Collection`) exists with 6 headers.
        - If Step 1 succeeds and Step 2 fails, Step 1's folder ID is preserved so retrying setup
          does not recreate the folder.
        """
        drive_ok = False
        folder_id = ""
        resolved_folder_name = ""
        drive_created = False

        # 1. Google Drive Auto Setup
        try:
            d_info = self.drive_client.ensure_app_folder(
                configured_folder_id=self.config.google_drive_folder_id,
                folder_name=folder_name,
            )
            drive_ok = True
            folder_id = d_info.folder_id
            resolved_folder_name = d_info.name
            drive_created = d_info.created
            self.record_operational_timestamps(drive_folder_name=resolved_folder_name)
            if on_drive_ready is not None:
                on_drive_ready(folder_id, resolved_folder_name)
        except Exception as exc:  # noqa: BLE001
            safe_err = sanitize_google_error(exc)
            self.logger.error(f"Auto setup Google Drive gagal: {safe_err}")
            return GoogleAutoSetupResult(
                drive_ready=False,
                drive_folder_id="",
                drive_folder_name="",
                drive_created=False,
                sheets_ready=False,
                spreadsheet_id=self.config.google_spreadsheet_id,
                spreadsheet_title=self._read_meta().get("spreadsheet_title", ""),
                spreadsheet_created=False,
                error_message=f"Setup Google Drive gagal: {safe_err}",
            )

        # 2. Google Spreadsheet Auto Setup
        try:
            s_info = self.sheets_client.ensure_app_spreadsheet(
                configured_spreadsheet_id=self.config.google_spreadsheet_id,
                title=spreadsheet_title,
                drive_client=self.drive_client,
            )
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self.record_operational_timestamps(
                validated_at=now_str,
                drive_folder_name=resolved_folder_name,
                spreadsheet_title=s_info.title,
            )
            if on_sheets_ready is not None:
                on_sheets_ready(s_info.spreadsheet_id, s_info.title)
            return GoogleAutoSetupResult(
                drive_ready=True,
                drive_folder_id=folder_id,
                drive_folder_name=resolved_folder_name,
                drive_created=drive_created,
                sheets_ready=True,
                spreadsheet_id=s_info.spreadsheet_id,
                spreadsheet_title=s_info.title,
                spreadsheet_created=s_info.created,
                error_message="",
            )
        except Exception as exc:  # noqa: BLE001
            safe_err = sanitize_google_error(exc)
            self.logger.error(f"Auto setup Google Spreadsheet gagal: {safe_err}")
            return GoogleAutoSetupResult(
                drive_ready=drive_ok,
                drive_folder_id=folder_id,
                drive_folder_name=resolved_folder_name,
                drive_created=drive_created,
                sheets_ready=False,
                spreadsheet_id="",
                spreadsheet_title="",
                spreadsheet_created=False,
                error_message=f"Setup Google Spreadsheet gagal: {safe_err}",
            )

    def is_ready_for_sync(self) -> tuple[bool, str]:
        """Check whether OAuth, Spreadsheet ID, and Drive Folder ID are configured and ready."""
        auth_stat = self.auth_manager.get_status(attempt_refresh=True)
        if not auth_stat.authenticated:
            return False, f"Akun Google belum terhubung ({auth_stat.status_label})."
        if not self.config.google_drive_folder_id:
            return False, "Folder Google Drive belum disiapkan. Klik 'Selesaikan Setup' pada halaman Google."
        if not self.config.google_spreadsheet_id:
            return False, "Google Spreadsheet belum disiapkan. Klik 'Selesaikan Setup' pada halaman Google."

        return True, "Ready"

    def get_integration_status(
        self, verify_live_connections: bool = False
    ) -> GoogleIntegrationStatusReport:
        """Build a safe status report without exposing tokens, client secrets, or cookies."""
        auth_stat = self.auth_manager.get_status(attempt_refresh=verify_live_connections)
        meta = self._read_meta()

        has_sheet_id = bool(self.config.google_spreadsheet_id)
        has_drive_id = bool(self.config.google_drive_folder_id)

        sheet_title = meta.get("spreadsheet_title", "") if has_sheet_id else ""
        drive_name = meta.get("drive_folder_name", "") if has_drive_id else ""

        sheets_conn = (
            f"Ready ('{sheet_title}')"
            if (has_sheet_id and sheet_title)
            else ("Ready (Not Tested)" if has_sheet_id else "Not Configured")
        )
        drive_conn = (
            f"Ready ('{drive_name}')"
            if (has_drive_id and drive_name)
            else ("Ready (Not Tested)" if has_drive_id else "Not Configured")
        )

        if verify_live_connections and auth_stat.authenticated:
            if has_sheet_id:
                try:
                    s_info = self.sheets_client.test_connection(self.config.google_spreadsheet_id)
                    sheet_title = s_info.title
                    sheets_conn = f"Connected ('{s_info.title}')"
                except GoogleIntegrationError as exc:
                    sheets_conn = f"Failed ({sanitize_google_error(exc)})"

            if has_drive_id:
                try:
                    d_info = self.drive_client.test_connection(self.config.google_drive_folder_id)
                    drive_name = d_info.name
                    drive_conn = f"Connected ('{d_info.name}')"
                except GoogleIntegrationError as exc:
                    drive_conn = f"Failed ({sanitize_google_error(exc)})"

            self.record_operational_timestamps(
                validated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                drive_folder_name=drive_name or None,
                spreadsheet_title=sheet_title or None,
            )
            meta = self._read_meta()
        elif not auth_stat.authenticated:
            if has_sheet_id:
                sheets_conn = "Waiting for Google Auth"
            if has_drive_id:
                drive_conn = "Waiting for Google Auth"

        pending_cnt = len(self.db.list_unsynced_products())

        return GoogleIntegrationStatusReport(
            auth_status=auth_stat,
            spreadsheet_configured=has_sheet_id,
            spreadsheet_display=_mask_resource_id(self.config.google_spreadsheet_id),
            sheets_connection_status=sheets_conn,
            drive_folder_configured=has_drive_id,
            drive_folder_display=_mask_resource_id(self.config.google_drive_folder_id),
            drive_connection_status=drive_conn,
            pending_sync_count=pending_cnt,
            last_validated_at=meta.get("last_validated_at", "-"),
            last_sync_at=self._resolve_last_sync_display(meta),
            drive_folder_name=drive_name or (DEFAULT_DRIVE_FOLDER_NAME if has_drive_id else ""),
            spreadsheet_title=sheet_title or (DEFAULT_SPREADSHEET_TITLE if has_sheet_id else ""),
        )

    def _resolve_local_screenshot_path(self, raw_path: str) -> Path | None:
        if not raw_path or not raw_path.strip():
            return None
        candidate = Path(raw_path.strip())
        if not candidate.is_absolute():
            candidate = (self.config.base_dir / candidate).resolve()
        else:
            candidate = candidate.resolve()
        return candidate

    @staticmethod
    def _compute_row_status(record: ProductRecord, drive_ok: bool, has_local_shot: bool) -> str:
        has_link = bool(record.affiliate_link and record.affiliate_link.strip())
        if has_local_shot and not drive_ok:
            return "drive_upload_failed"
        if has_link and (drive_ok or not has_local_shot):
            return "completed"
        if not has_link:
            return "collected_no_link"
        return "completed"

    def sync_products(
        self,
        records: list[ProductRecord],
        is_retry: bool = False,
    ) -> GoogleSyncSummary:
        """Upload screenshots to Google Drive, append rows to Google Sheets, and update SQLite safely."""
        summary = GoogleSyncSummary(total_candidates=len(records))
        if not records:
            return summary

        ready, reason = self.is_ready_for_sync()
        if not ready:
            raise GoogleIntegrationError(reason)

        sheet_tab: str | None = None
        existing_sigs: set[str] | None = None
        sig_row_map: dict[str, int] | None = None
        queued_kantor_rows: list[SheetProductRow] = []

        try:
            sheet_tab, existing_sigs, sig_row_map = self.sheets_client.ensure_headers_and_load_existing(
                self.config.google_spreadsheet_id
            )
        except GoogleIntegrationError as exc:
            safe_err = sanitize_google_error(exc)
            self.logger.error(
                f"Gagal menginisialisasi koneksi Google Sheets sebelum sinkronisasi: {safe_err}"
            )

        for rec in records:
            if rec.id is None:
                continue

            local_shot = self._resolve_local_screenshot_path(rec.screenshot_path)
            has_local_shot = local_shot is not None
            drive_url = (rec.screenshot_drive_link or "").strip()
            drive_file_id = (rec.drive_file_id or "").strip()
            drive_ok = False
            item_errors: list[str] = []

            if rec.drive_status == "uploaded" and drive_url:
                drive_ok = True
                summary.drive_skipped += 1
            elif has_local_shot and local_shot is not None:
                try:
                    up_res = self.drive_client.upload_screenshot(
                        local_path=local_shot,
                        folder_id=self.config.google_drive_folder_id,
                        keyword=rec.keyword,
                    )
                    drive_file_id = up_res.file_id
                    drive_url = up_res.web_view_link
                    drive_ok = True
                    rec.drive_file_id = drive_file_id
                    rec.screenshot_drive_link = drive_url
                    rec.drive_status = "uploaded"
                    self.db.update_product(
                        rec.id,
                        drive_file_id=drive_file_id,
                        screenshot_drive_link=drive_url,
                        drive_status="uploaded",
                    )
                    summary.drive_uploaded += 1
                except Exception as exc:
                    safe_err = sanitize_google_error(exc)
                    drive_url = ""
                    drive_file_id = ""
                    drive_ok = False
                    rec.screenshot_drive_link = ""
                    rec.drive_file_id = ""
                    rec.drive_status = "failed"
                    item_errors.append(f"Drive: {safe_err}")
                    self.db.update_product(
                        rec.id,
                        drive_file_id="",
                        screenshot_drive_link="",
                        drive_status="failed",
                        status="drive_upload_failed",
                        sync_error=safe_err,
                    )
                    summary.drive_failed += 1
            else:
                rec.drive_status = "skipped_no_screenshot"
                self.db.update_product(rec.id, drive_status="skipped_no_screenshot")
                summary.drive_skipped += 1

            row_status = self._compute_row_status(
                rec, drive_ok=drive_ok, has_local_shot=has_local_shot
            )
            sheet_row = SheetProductRow(
                keyword=rec.keyword,
                product_title=rec.product_title,
                affiliate_link=rec.affiliate_link,
                screenshot_link=drive_url,
                collected_timestamp=rec.collected_at,
                status=row_status,
            )

            try:
                append_res = self.sheets_client.append_or_repair_row(
                    spreadsheet_id=self.config.google_spreadsheet_id,
                    row=sheet_row,
                    sheet_name=sheet_tab,
                    existing_signatures=existing_sigs,
                    signature_row_map=sig_row_map,
                    allow_repair_update=is_retry and drive_ok,
                )
                sheets_state = (
                    "duplicate_skipped" if append_res.duplicate_skipped else "synced"
                )
                rec.sheets_status = sheets_state
                final_error = "; ".join(item_errors)
                self.db.update_product(
                    rec.id,
                    sheets_status=sheets_state,
                    status=row_status,
                    sync_error=final_error,
                )

                if append_res.duplicate_skipped:
                    summary.sheets_duplicates_skipped += 1
                else:
                    summary.sheets_written += 1
                    queued_kantor_rows.append(sheet_row)

                if (
                    self.config.cleanup_local_screenshots
                    and drive_ok
                    and local_shot is not None
                    and local_shot.exists()
                ):
                    try:
                        local_shot.unlink()
                    except OSError:
                        pass

            except Exception as exc:
                safe_err = sanitize_google_error(exc)
                item_errors.append(f"Sheets: {safe_err}")
                rec.sheets_status = "failed"
                self.db.update_product(
                    rec.id,
                    sheets_status="failed",
                    sync_error="; ".join(item_errors),
                )
                summary.sheets_failed += 1

        if (
            summary.drive_uploaded > 0
            or summary.sheets_written > 0
            or summary.sheets_duplicates_skipped > 0
        ):
            self.record_operational_timestamps(
                synced_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            )

        if queued_kantor_rows:
            try:
                self.sheets_client.queue_products_to_kantor(
                    self.config.google_spreadsheet_id,
                    queued_kantor_rows,
                )
            except Exception as exc:  # noqa: BLE001
                self.logger.warning(
                    f"Sinkronisasi otomatis ke tab Papan Kerja dilewati: {sanitize_google_error(exc)}"
                )

        return summary

    def _best_effort_setup_kantor_workspace(
        self,
        *,
        folder_id: str,
        spreadsheet_id: str,
    ) -> None:
        """Best-effort provisioning of Kantor AI Drive subfolders and `Papan Kerja` tab."""
        try:
            self.ensure_kantor_ai_workspace(
                folder_id=folder_id,
                spreadsheet_id=spreadsheet_id,
            )
        except Exception as exc:  # noqa: BLE001
            self.logger.warning(
                f"Penyiapan otomatis workspace Kantor AI dilewati: {sanitize_google_error(exc)}"
            )

    def ensure_kantor_ai_workspace(
        self,
        *,
        folder_id: str = "",
        spreadsheet_id: str = "",
    ) -> dict[str, str]:
        """Ensure Kantor AI Drive subfolders (`Foto Produk`, `Siap Posting`) and `Papan Kerja` sheet tab."""
        target_folder = (folder_id or self.config.google_drive_folder_id or "").strip()
        target_sheet = (spreadsheet_id or self.config.google_spreadsheet_id or "").strip()
        result: dict[str, str] = {}
        if target_folder:
            foto_info = self.drive_client.ensure_subfolder(target_folder, "Foto Produk")
            siap_info = self.drive_client.ensure_subfolder(target_folder, "Siap Posting")
            result["foto_produk_folder_id"] = foto_info.folder_id
            result["siap_posting_folder_id"] = siap_info.folder_id
        if target_sheet:
            tab_name = self.sheets_client.ensure_kantor_worksheet(target_sheet)
            result["papan_kerja_tab"] = tab_name
        return result

    def retry_unsynced_products(self, keyword: str | None = None) -> GoogleSyncSummary:
        """Safely retry pending or failed Drive uploads and Sheets writes stored in collector.db."""
        pending = self.db.list_unsynced_products(keyword=keyword)
        if not pending:
            self.logger.info(
                "Tidak ada produk pending/gagal yang memerlukan retry sinkronisasi Google."
            )
            return GoogleSyncSummary(total_candidates=0)

        self.logger.info(f"Menjalankan retry sinkronisasi Google untuk {len(pending)} produk...")
        return self.sync_products(pending, is_retry=True)
