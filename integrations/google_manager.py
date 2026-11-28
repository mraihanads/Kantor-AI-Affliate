"""High-level coordinator for Google OAuth, Drive screenshot uploads, Sheets sync, and retries."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from browser.session_manager import apply_secure_permissions
from config import AppConfig
from database.db import ProductDatabase, ProductRecord
from integrations.google_auth import GoogleAuthManager, GoogleAuthStatus, sanitize_google_error
from integrations.google_drive import GoogleDriveClient
from integrations.google_sheets import GoogleSheetsClient, SheetProductRow
from utils.exceptions import GoogleIntegrationError


def _mask_resource_id(raw_id: str) -> str:
    cleaned = (raw_id or "").strip()
    if not cleaned:
        return "Not Configured"
    if len(cleaned) <= 10:
        return "Configured"
    return f"Configured ({cleaned[:4]}...{cleaned[-4:]})"


@dataclass(frozen=True)
class GoogleIntegrationStatusReport:
    """Safe, credential-free status report for CLI menu [5] Google Integration Status."""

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
    """Orchestrates Stage 4 Google Drive uploads, Google Sheets appends, DB updates, and retries."""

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
        self.auth_manager = auth_manager or GoogleAuthManager(
            credentials_path=config.google_credentials_path,
            token_path=config.google_token_path,
            logger=logger,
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
        self.meta_path = (config.google_credentials_path.parent / "google_meta.json").resolve()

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

    def record_operational_timestamps(
        self,
        *,
        validated_at: str | None = None,
        synced_at: str | None = None,
        reset_validation: bool = False,
    ) -> None:
        """Persist non-sensitive operational timestamps (never tokens or secrets)."""
        meta = self._read_meta()
        if reset_validation:
            meta.pop("last_validated_at", None)
        if validated_at is not None:
            meta["last_validated_at"] = validated_at
        if synced_at is not None:
            meta["last_sync_at"] = synced_at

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

    def _resolve_last_sync_display(self, meta: dict[str, str]) -> str:
        stored = (meta.get("last_sync_at") or "").strip()
        if stored:
            return stored
        # Fallback to latest synced record timestamp in SQLite if present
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
        """Update in-memory configuration after CLI updates Spreadsheet ID or Drive Folder ID."""
        self.config = new_config

    def is_ready_for_sync(self) -> tuple[bool, str]:
        """Check whether OAuth, Spreadsheet ID, and Drive Folder ID are configured and ready."""
        if not self.config.google_spreadsheet_id:
            return False, "Spreadsheet ID belum dikonfigurasi pada .env / Google Configuration."
        if not self.config.google_drive_folder_id:
            return False, "Drive Folder ID belum dikonfigurasi pada .env / Google Configuration."

        auth_stat = self.auth_manager.get_status(attempt_refresh=True)
        if not auth_stat.authenticated:
            return False, f"Akun Google belum terautentikasi ({auth_stat.status_label})."

        return True, "Ready"

    def get_integration_status(
        self, verify_live_connections: bool = False
    ) -> GoogleIntegrationStatusReport:
        """Build a safe status report without exposing tokens, client secrets, or cookies."""
        auth_stat = self.auth_manager.get_status(attempt_refresh=verify_live_connections)
        has_sheet_id = bool(self.config.google_spreadsheet_id)
        has_drive_id = bool(self.config.google_drive_folder_id)

        sheets_conn = "Ready (Not Tested)" if has_sheet_id else "Not Configured"
        drive_conn = "Ready (Not Tested)" if has_drive_id else "Not Configured"

        if verify_live_connections and auth_stat.authenticated:
            if has_sheet_id:
                try:
                    s_info = self.sheets_client.test_connection(self.config.google_spreadsheet_id)
                    sheets_conn = f"Connected ('{s_info.title}')"
                except GoogleIntegrationError as exc:
                    sheets_conn = f"Failed ({sanitize_google_error(exc)})"

            if has_drive_id:
                try:
                    d_info = self.drive_client.test_connection(self.config.google_drive_folder_id)
                    drive_conn = f"Connected ('{d_info.name}')"
                except GoogleIntegrationError as exc:
                    drive_conn = f"Failed ({sanitize_google_error(exc)})"
        elif not auth_stat.authenticated:
            if has_sheet_id:
                sheets_conn = "Waiting for Google Auth"
            if has_drive_id:
                drive_conn = "Waiting for Google Auth"

        if verify_live_connections:
            self.record_operational_timestamps(
                validated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            )

        meta = self._read_meta()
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

        # Preload existing sheet headers & dedup signatures once per batch
        sheet_tab: str | None = None
        existing_sigs: set[str] | None = None
        sig_row_map: dict[str, int] | None = None

        try:
            sheet_tab, existing_sigs, sig_row_map = self.sheets_client.ensure_headers_and_load_existing(
                self.config.google_spreadsheet_id
            )
        except GoogleIntegrationError as exc:
            safe_err = sanitize_google_error(exc)
            self.logger.error(f"Gagal menginisialisasi koneksi Google Sheets sebelum sinkronisasi: {safe_err}")
            # Note: we STILL proceed with Drive upload per item if possible, then mark sheets_status='failed'

        for rec in records:
            if rec.id is None:
                continue

            local_shot = self._resolve_local_screenshot_path(rec.screenshot_path)
            has_local_shot = local_shot is not None
            drive_url = (rec.screenshot_drive_link or "").strip()
            drive_file_id = (rec.drive_file_id or "").strip()
            drive_ok = False
            item_errors: list[str] = []

            # STEP 1: Google Drive Screenshot Upload (reuses prior upload on retry!)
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
                    # NEVER fabricate screenshot URL when Drive upload fails!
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

            # STEP 2: Google Sheets Append / Safe Retry Update
            row_status = self._compute_row_status(rec, drive_ok=drive_ok, has_local_shot=has_local_shot)
            sheet_row = SheetProductRow(
                keyword=rec.keyword,
                product_title=rec.product_title,
                affiliate_link=rec.affiliate_link,
                screenshot_link=drive_url,  # Strictly empty string if Drive failed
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
                final_overall_status = row_status
                self.db.update_product(
                    rec.id,
                    sheets_status=sheets_state,
                    status=final_overall_status,
                    sync_error=final_error,
                )

                if append_res.duplicate_skipped:
                    summary.sheets_duplicates_skipped += 1
                else:
                    summary.sheets_written += 1

                # Optional cleanup ONLY if both Drive and Sheets succeeded cleanly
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
                # Preserve local product data, affiliate_link, and screenshot intact!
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

        return summary

    def retry_unsynced_products(self, keyword: str | None = None) -> GoogleSyncSummary:
        """Safely retry pending or failed Drive uploads and Sheets writes stored in collector.db."""
        pending = self.db.list_unsynced_products(keyword=keyword)
        if not pending:
            self.logger.info("Tidak ada produk pending/gagal yang memerlukan retry sinkronisasi Google.")
            return GoogleSyncSummary(total_candidates=0)

        self.logger.info(f"Menjalankan retry sinkronisasi Google untuk {len(pending)} produk...")
        return self.sync_products(pending, is_retry=True)
