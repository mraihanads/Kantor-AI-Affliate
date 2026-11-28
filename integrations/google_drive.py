"""Official Google Drive API v3 client for uploading PNG product screenshots safely."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from browser.session_manager import assert_not_session_artifact
from collector.screenshot_manager import PNG_MAGIC_BYTES
from integrations.google_auth import GoogleAuthManager, sanitize_google_error
from utils.exceptions import DriveUploadError, SessionSecurityError
from utils.validator import extract_or_validate_drive_folder_id, slugify

_FORBIDDEN_FILENAME_KEYWORDS = (
    "credential",
    "token",
    "secret",
    "cookie",
    "storage_state",
    "session",
    ".env",
    ".db",
    ".log",
)


@dataclass(frozen=True)
class DriveFolderInfo:
    """Verified Google Drive destination folder metadata."""

    folder_id: str
    name: str


@dataclass(frozen=True)
class DriveUploadResult:
    """Result of uploading a PNG product screenshot to Google Drive."""

    file_id: str
    file_name: str
    web_view_link: str


def assert_safe_screenshot_for_drive_upload(
    file_path: Path,
    screenshot_root: Path,
    session_dir: Path,
    credentials_dir: Path,
) -> Path:
    """Strictly enforce that ONLY genuine PNG screenshots inside `output/screenshots/` can be uploaded.

    Blocks cookies, Playwright session files, OAuth credentials/tokens, databases, and logs.
    """
    resolved_file = Path(file_path).resolve()
    resolved_screenshots = Path(screenshot_root).resolve()
    resolved_credentials = Path(credentials_dir).resolve()

    # 1. Block session artifacts explicitly
    assert_not_session_artifact(resolved_file, session_dir)

    # 2. Block anything inside credentials/
    try:
        resolved_file.relative_to(resolved_credentials)
        raise SessionSecurityError(
            "Operasi ditolak demi keamanan: dilarang mengunggah file dari direktori credentials ke Google Drive."
        )
    except ValueError:
        pass

    # 3. Block sensitive filenames anywhere
    lowered_name = resolved_file.name.lower()
    if any(marker in lowered_name for marker in _FORBIDDEN_FILENAME_KEYWORDS):
        raise SessionSecurityError(
            f"Operasi ditolak demi keamanan: nama file '{resolved_file.name}' dilarang diunggah ke Google Drive."
        )

    # 4. Require file to reside strictly within output/screenshots/
    try:
        resolved_file.relative_to(resolved_screenshots)
    except ValueError as exc:
        raise SessionSecurityError(
            "Operasi ditolak: hanya file screenshot produk di dalam direktori 'output/screenshots/' yang diizinkan diunggah."
        ) from exc

    # 5. Require existing .png file with genuine PNG magic bytes
    if resolved_file.suffix.lower() != ".png":
        raise DriveUploadError(
            f"Hanya file gambar berformat .png yang dapat diunggah (diterima: '{resolved_file.suffix}')."
        )

    if not resolved_file.exists() or not resolved_file.is_file():
        raise DriveUploadError(
            f"File screenshot lokal tidak ditemukan: '{resolved_file.name}'"
        )

    try:
        with resolved_file.open("rb") as handle:
            header = handle.read(len(PNG_MAGIC_BYTES))
        if header != PNG_MAGIC_BYTES:
            raise DriveUploadError(
                f"File '{resolved_file.name}' bukan berkas gambar PNG yang valid."
            )
    except OSError as exc:
        raise DriveUploadError(f"Gagal membaca file screenshot lokal: {exc}") from exc

    return resolved_file


class GoogleDriveClient:
    """Uploads product PNG screenshots to Google Drive (`Shopee Collector Images`) via Drive API v3."""

    def __init__(
        self,
        auth_manager: GoogleAuthManager,
        screenshot_root: Path,
        session_dir: Path,
        credentials_dir: Path,
        logger: logging.Logger,
        drive_service: Any | None = None,
    ) -> None:
        self.auth_manager = auth_manager
        self.screenshot_root = Path(screenshot_root).resolve()
        self.session_dir = Path(session_dir).resolve()
        self.credentials_dir = Path(credentials_dir).resolve()
        self.logger = logger
        self._injected_service = drive_service

    def _get_service(self) -> Any:
        if self._injected_service is not None:
            return self._injected_service
        creds = self.auth_manager.get_valid_credentials()
        try:
            from googleapiclient.discovery import build

            return build("drive", "v3", credentials=creds, cache_discovery=False)
        except Exception as exc:
            raise DriveUploadError(
                f"Gagal menginisialisasi Google Drive API client: {sanitize_google_error(exc)}"
            ) from exc

    def test_connection(self, folder_id: str) -> DriveFolderInfo:
        """Verify access to the configured Google Drive folder."""
        clean_folder_id = extract_or_validate_drive_folder_id(folder_id)
        service = self._get_service()
        try:
            meta = (
                service.files()
                .get(
                    fileId=clean_folder_id,
                    fields="id, name, mimeType, trashed",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except Exception as exc:
            safe_err = sanitize_google_error(exc)
            self.logger.error(f"Tes koneksi Google Drive gagal: {safe_err}")
            raise DriveUploadError(
                f"Gagal mengakses folder Google Drive ('{clean_folder_id}'): {safe_err}"
            ) from exc

        if meta.get("trashed"):
            raise DriveUploadError(
                f"Folder Google Drive '{meta.get('name', clean_folder_id)}' berada di Trash."
            )
        if meta.get("mimeType") != "application/vnd.google-apps.folder":
            raise DriveUploadError(
                "ID Google Drive yang diberikan bukan sebuah folder."
            )

        folder_name = str(meta.get("name") or clean_folder_id)
        self.logger.info(f"Koneksi Google Drive berhasil ke folder: '{folder_name}'")
        return DriveFolderInfo(folder_id=clean_folder_id, name=folder_name)

    def _file_exists_in_folder(self, service: Any, folder_id: str, filename: str) -> bool:
        escaped_name = filename.replace("\\", "\\\\").replace("'", "\\'")
        query = f"'{folder_id}' in parents and name = '{escaped_name}' and trashed = false"
        resp = (
            service.files()
            .list(
                q=query,
                fields="files(id, name)",
                pageSize=1,
                supportsAllDrives=True,
                includeItemsFromAllDrives=True,
            )
            .execute()
        )
        files = resp.get("files", [])
        return bool(files)

    def resolve_unique_remote_name(
        self,
        service: Any,
        folder_id: str,
        local_file: Path,
        keyword: str = "",
    ) -> str:
        """Build a unique PNG filename in the target Drive folder without overwriting existing files."""
        stem = local_file.stem
        kw_slug = slugify(keyword) if keyword.strip() else ""
        base_stem = f"{kw_slug}_{stem}" if kw_slug and not stem.startswith(kw_slug) else stem

        candidate = f"{base_stem}.png"
        suffix_idx = 2
        while self._file_exists_in_folder(service, folder_id, candidate):
            candidate = f"{base_stem}_{suffix_idx}.png"
            suffix_idx += 1
        return candidate

    def upload_screenshot(
        self,
        local_path: Path | str,
        folder_id: str,
        keyword: str = "",
    ) -> DriveUploadResult:
        """Validate and upload a single product PNG screenshot to Google Drive.

        Never fabricates a Drive link on failure.
        """
        clean_folder_id = extract_or_validate_drive_folder_id(folder_id)
        safe_path = assert_safe_screenshot_for_drive_upload(
            file_path=Path(local_path),
            screenshot_root=self.screenshot_root,
            session_dir=self.session_dir,
            credentials_dir=self.credentials_dir,
        )

        service = self._get_service()

        try:
            from googleapiclient.http import MediaFileUpload

            unique_name = self.resolve_unique_remote_name(
                service=service,
                folder_id=clean_folder_id,
                local_file=safe_path,
                keyword=keyword,
            )
            file_metadata = {
                "name": unique_name,
                "parents": [clean_folder_id],
            }
            media = MediaFileUpload(
                str(safe_path),
                mimetype="image/png",
                resumable=False,
            )
            created = (
                service.files()
                .create(
                    body=file_metadata,
                    media_body=media,
                    fields="id, name, webViewLink",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except Exception as exc:
            safe_err = sanitize_google_error(exc)
            self.logger.error(f"Gagal mengunggah screenshot '{safe_path.name}' ke Google Drive: {safe_err}")
            raise DriveUploadError(
                f"Upload screenshot ke Google Drive gagal: {safe_err}"
            ) from exc

        file_id = str(created.get("id") or "").strip()
        if not file_id:
            self.logger.error("Google Drive API tidak mengembalikan file ID setelah upload.")
            raise DriveUploadError("Upload Google Drive gagal: file ID kosong.")

        web_link = str(created.get("webViewLink") or "").strip()
        if not web_link:
            web_link = f"https://drive.google.com/file/d/{file_id}/view"

        self.logger.info(f"Drive upload completed: {unique_name} (ID: {file_id})")
        return DriveUploadResult(
            file_id=file_id,
            file_name=str(created.get("name") or unique_name),
            web_view_link=web_link,
        )
