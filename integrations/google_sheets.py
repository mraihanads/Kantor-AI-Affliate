"""Official Google Sheets API v4 client with automatic Spreadsheet & header setup."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from database.db import normalize_title, normalize_url
from integrations.google_auth import GoogleAuthManager, sanitize_google_error
from utils.exceptions import InvalidInputError, SheetsWriteError
from utils.validator import extract_or_validate_spreadsheet_id

if TYPE_CHECKING:
    from integrations.google_drive import GoogleDriveClient

DEFAULT_SPREADSHEET_TITLE = "Shopee Affiliate Product Collection"

GOOGLE_SHEETS_HEADERS = [
    "Keyword",
    "Product Title",
    "Affiliate Link",
    "Screenshot Link",
    "Collected Timestamp",
    "Status",
]


@dataclass(frozen=True)
class SpreadsheetInfo:
    """Verified Google Spreadsheet metadata."""

    spreadsheet_id: str
    title: str
    primary_sheet_name: str
    created: bool = False


@dataclass(frozen=True)
class SheetProductRow:
    """Structured row matching the 6 required columns of Shopee Affiliate Product Collector."""

    keyword: str
    product_title: str
    affiliate_link: str
    screenshot_link: str
    collected_timestamp: str
    status: str

    def to_values(self) -> list[str]:
        return [
            self.keyword.strip(),
            self.product_title.strip(),
            self.affiliate_link.strip(),
            self.screenshot_link.strip(),
            self.collected_timestamp.strip(),
            self.status.strip(),
        ]


@dataclass(frozen=True)
class SheetsAppendResult:
    """Outcome of writing or updating a product row in Google Sheets."""

    written: bool
    duplicate_skipped: bool
    updated_range: str = ""


def _quote_sheet_title(sheet_name: str) -> str:
    escaped = sheet_name.replace("'", "''")
    return f"'{escaped}'"


def _row_dedup_signatures(keyword: str, product_title: str, affiliate_link: str) -> list[str]:
    sigs: list[str] = []
    norm_aff = normalize_url(affiliate_link)
    if norm_aff:
        sigs.append(f"aff:{norm_aff}")
    norm_title = normalize_title(product_title)
    norm_kw = normalize_title(keyword)
    if norm_title:
        sigs.append(f"kw_title:{norm_kw}:{norm_title}")
    return sigs


class GoogleSheetsClient:
    """Creates/verifies Google Spreadsheets and appends non-duplicate product records via Sheets API v4."""

    def __init__(
        self,
        auth_manager: GoogleAuthManager,
        logger: logging.Logger,
        sheets_service: Any | None = None,
    ) -> None:
        self.auth_manager = auth_manager
        self.logger = logger
        self._injected_service = sheets_service

    def _get_service(self) -> Any:
        if self._injected_service is not None:
            return self._injected_service
        creds = self.auth_manager.get_valid_credentials()
        try:
            from googleapiclient.discovery import build

            return build("sheets", "v4", credentials=creds, cache_discovery=False)
        except Exception as exc:
            raise SheetsWriteError(
                f"Gagal menginisialisasi Google Sheets API client: {sanitize_google_error(exc)}"
            ) from exc

    def test_connection(self, spreadsheet_id: str) -> SpreadsheetInfo:
        """Verify access to the configured Google Spreadsheet and read its primary sheet tab."""
        clean_id = extract_or_validate_spreadsheet_id(spreadsheet_id)
        service = self._get_service()
        try:
            meta = (
                service.spreadsheets()
                .get(
                    spreadsheetId=clean_id,
                    fields="spreadsheetId,properties.title,sheets.properties.title",
                )
                .execute()
            )
        except Exception as exc:
            safe_err = sanitize_google_error(exc)
            self.logger.error(f"Tes koneksi Google Sheets gagal: {safe_err}")
            raise SheetsWriteError(
                f"Gagal mengakses Google Spreadsheet: {safe_err}"
            ) from exc

        doc_title = str(meta.get("properties", {}).get("title") or clean_id)
        sheets_list = meta.get("sheets", [])
        first_tab = "Sheet1"
        if sheets_list and isinstance(sheets_list[0], dict):
            first_tab = str(sheets_list[0].get("properties", {}).get("title") or "Sheet1")

        self.logger.info(
            f"Koneksi Google Sheets berhasil: '{doc_title}' (Tab utama: '{first_tab}')"
        )
        return SpreadsheetInfo(
            spreadsheet_id=clean_id,
            title=doc_title,
            primary_sheet_name=first_tab,
            created=False,
        )

    def create_app_spreadsheet(
        self,
        title: str = DEFAULT_SPREADSHEET_TITLE,
        primary_sheet_name: str = "Sheet1",
    ) -> SpreadsheetInfo:
        """Create a new Google Spreadsheet with the exact 6 collector headers in row 1."""
        clean_title = (title or DEFAULT_SPREADSHEET_TITLE).strip()
        clean_tab = (primary_sheet_name or "Sheet1").strip()
        service = self._get_service()

        body = {
            "properties": {"title": clean_title},
            "sheets": [{"properties": {"title": clean_tab}}],
        }
        try:
            created = (
                service.spreadsheets()
                .create(
                    body=body,
                    fields="spreadsheetId,properties.title,sheets.properties.title",
                )
                .execute()
            )
        except Exception as exc:
            safe_err = sanitize_google_error(exc)
            self.logger.error(f"Gagal membuat Google Spreadsheet otomatis: {safe_err}")
            raise SheetsWriteError(
                f"Gagal membuat Spreadsheet '{clean_title}': {safe_err}"
            ) from exc

        new_id = str(created.get("spreadsheetId") or "").strip()
        if not new_id:
            raise SheetsWriteError(
                "Google Sheets tidak mengembalikan ID saat pembuatan Spreadsheet otomatis."
            )

        doc_title = str(created.get("properties", {}).get("title") or clean_title)
        sheets_list = created.get("sheets") or []
        actual_tab = clean_tab
        if sheets_list and isinstance(sheets_list[0], dict):
            actual_tab = str(
                sheets_list[0].get("properties", {}).get("title") or clean_tab
            )

        # Write canonical 6-column collector headers immediately
        quoted_tab = _quote_sheet_title(actual_tab)
        try:
            service.spreadsheets().values().update(
                spreadsheetId=new_id,
                range=f"{quoted_tab}!A1:F1",
                valueInputOption="RAW",
                body={"values": [GOOGLE_SHEETS_HEADERS]},
            ).execute()
        except Exception as exc:
            safe_err = sanitize_google_error(exc)
            raise SheetsWriteError(
                f"Spreadsheet dibuat namun gagal menulis header kolom awal: {safe_err}"
            ) from exc

        self.logger.info(
            f"Google Spreadsheet dibuat otomatis dengan header lengkap: '{doc_title}'"
        )
        return SpreadsheetInfo(
            spreadsheet_id=new_id,
            title=doc_title,
            primary_sheet_name=actual_tab,
            created=True,
        )

    def ensure_app_spreadsheet(
        self,
        configured_spreadsheet_id: str = "",
        title: str = DEFAULT_SPREADSHEET_TITLE,
        drive_client: "GoogleDriveClient | None" = None,
    ) -> SpreadsheetInfo:
        """Reuse existing valid Spreadsheet (and verify headers) or create it automatically without duplicates."""
        candidate_id = (configured_spreadsheet_id or "").strip()
        if candidate_id:
            try:
                clean_candidate = extract_or_validate_spreadsheet_id(candidate_id)
                not_trashed = (
                    drive_client.is_file_active(clean_candidate)
                    if drive_client is not None
                    else True
                )
                if not_trashed:
                    info = self.test_connection(clean_candidate)
                    self.ensure_headers_and_load_existing(
                        info.spreadsheet_id, sheet_name=info.primary_sheet_name
                    )
                    return info
                self.logger.warning(
                    "Spreadsheet tersimpan berada di Trash atau tidak lagi aktif; menyiapkan Spreadsheet aplikasi..."
                )
            except (SheetsWriteError, InvalidInputError) as exc:
                self.logger.warning(
                    f"Spreadsheet tersimpan tidak dapat diakses ({sanitize_google_error(exc)}); "
                    "mencari atau membuat Spreadsheet otomatis..."
                )

        if drive_client is not None:
            found = drive_client.find_existing_spreadsheet_file(title=title)
            if found is not None:
                found_id, _ = found
                try:
                    info = self.test_connection(found_id)
                    self.ensure_headers_and_load_existing(
                        info.spreadsheet_id, sheet_name=info.primary_sheet_name
                    )
                    self.logger.info(
                        f"Menggunakan Google Spreadsheet yang sudah tersedia: '{info.title}'"
                    )
                    return info
                except (SheetsWriteError, InvalidInputError):
                    pass

        return self.create_app_spreadsheet(title=title)

    def ensure_headers_and_load_existing(
        self,
        spreadsheet_id: str,
        sheet_name: str | None = None,
    ) -> tuple[str, set[str], dict[str, int]]:
        """Ensure header row exists if sheet is empty, and return existing dedup signatures & row numbers."""
        info = self.test_connection(spreadsheet_id)
        target_tab = sheet_name or info.primary_sheet_name
        quoted_tab = _quote_sheet_title(target_tab)
        service = self._get_service()

        try:
            read_resp = (
                service.spreadsheets()
                .values()
                .get(
                    spreadsheetId=info.spreadsheet_id,
                    range=f"{quoted_tab}!A1:F",
                )
                .execute()
            )
        except Exception as exc:
            safe_err = sanitize_google_error(exc)
            raise SheetsWriteError(
                f"Gagal membaca baris yang ada pada Google Sheets: {safe_err}"
            ) from exc

        rows: list[list[str]] = read_resp.get("values", [])
        if not rows or all(not str(cell).strip() for cell in rows[0]):
            try:
                service.spreadsheets().values().update(
                    spreadsheetId=info.spreadsheet_id,
                    range=f"{quoted_tab}!A1:F1",
                    valueInputOption="RAW",
                    body={"values": [GOOGLE_SHEETS_HEADERS]},
                ).execute()
            except Exception as exc:
                safe_err = sanitize_google_error(exc)
                raise SheetsWriteError(
                    f"Gagal menginisialisasi baris header Google Sheets: {safe_err}"
                ) from exc
            return target_tab, set(), {}

        signatures: set[str] = set()
        sig_to_row_num: dict[str, int] = {}

        for idx, row in enumerate(rows[1:], start=2):
            kw = str(row[0]) if len(row) > 0 else ""
            title = str(row[1]) if len(row) > 1 else ""
            aff = str(row[2]) if len(row) > 2 else ""
            for sig in _row_dedup_signatures(kw, title, aff):
                signatures.add(sig)
                sig_to_row_num[sig] = idx

        return target_tab, signatures, sig_to_row_num

    def append_or_repair_row(
        self,
        spreadsheet_id: str,
        row: SheetProductRow,
        *,
        sheet_name: str | None = None,
        existing_signatures: set[str] | None = None,
        signature_row_map: dict[str, int] | None = None,
        allow_repair_update: bool = False,
    ) -> SheetsAppendResult:
        """Append a new product row to Google Sheets while preventing duplicates."""
        clean_id = extract_or_validate_spreadsheet_id(spreadsheet_id)
        service = self._get_service()

        if sheet_name is None or existing_signatures is None or signature_row_map is None:
            sheet_name, existing_signatures, signature_row_map = self.ensure_headers_and_load_existing(
                clean_id, sheet_name=sheet_name
            )

        quoted_tab = _quote_sheet_title(sheet_name)
        row_sigs = _row_dedup_signatures(
            row.keyword, row.product_title, row.affiliate_link
        )

        matched_sig = next((s for s in row_sigs if s in existing_signatures), None)
        if matched_sig is not None:
            if allow_repair_update and matched_sig in signature_row_map and row.screenshot_link:
                row_num = signature_row_map[matched_sig]
                target_range = f"{quoted_tab}!D{row_num}:F{row_num}"
                try:
                    service.spreadsheets().values().update(
                        spreadsheetId=clean_id,
                        range=target_range,
                        valueInputOption="USER_ENTERED",
                        body={
                            "values": [
                                [
                                    row.screenshot_link.strip(),
                                    row.collected_timestamp.strip(),
                                    row.status.strip(),
                                ]
                            ]
                        },
                    ).execute()
                    self.logger.info(f"Google Sheets updated (repaired row {row_num})")
                    return SheetsAppendResult(
                        written=True,
                        duplicate_skipped=False,
                        updated_range=target_range,
                    )
                except Exception as exc:
                    safe_err = sanitize_google_error(exc)
                    raise SheetsWriteError(
                        f"Gagal memperbarui baris retry pada Google Sheets: {safe_err}"
                    ) from exc

            self.logger.info(
                f"Baris duplikat dilewati pada Google Sheets: '{row.product_title}'"
            )
            return SheetsAppendResult(written=False, duplicate_skipped=True)

        try:
            resp = (
                service.spreadsheets()
                .values()
                .append(
                    spreadsheetId=clean_id,
                    range=f"{quoted_tab}!A:F",
                    valueInputOption="USER_ENTERED",
                    insertDataOption="INSERT_ROWS",
                    body={"values": [row.to_values()]},
                )
                .execute()
            )
        except Exception as exc:
            safe_err = sanitize_google_error(exc)
            self.logger.error(f"Gagal menulis data ke Google Sheets: {safe_err}")
            raise SheetsWriteError(
                f"Penulisan baris ke Google Sheets gagal: {safe_err}"
            ) from exc

        updated_range = str(resp.get("updates", {}).get("updatedRange") or "")
        for sig in row_sigs:
            existing_signatures.add(sig)

        self.logger.info(f"Google Sheets updated: '{row.product_title}'")
        return SheetsAppendResult(
            written=True,
            duplicate_skipped=False,
            updated_range=updated_range,
        )
